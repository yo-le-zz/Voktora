"""
Voktora — p2p.service
Écoute réseau, connexions vers les contacts et règles d'adresses.

Seuls les contacts connus (leur clé publique est dans votre carnet) peuvent ouvrir une session : tout autre appelant est
refusé pendant la poignée de main. Par défaut, seules les adresses privées (LAN), Tailscale et locales sont acceptées,
dans les deux sens ; les adresses publiques exigent le réglage explicite « allow_public ».
"""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sync import net

from . import projectsync as ps
from .channel import HandshakeError, handshake_initiator, handshake_responder
from .identity import Identity
from .session import Session, SessionError
from .store import Contact, P2PStore, Share, parse_address

MAX_SESSIONS = 16
MAX_PENDING_HANDSHAKES = 8
CONNECT_TIMEOUT = 8.0
AUTO_SYNC_EVERY = 300.0


def _noop(*_a, **_k):
    return None


@dataclass
class Hooks:
    """Points d'accroche vers l'interface. Chaque rappel est optionnel ; les valeurs par défaut sont prudentes (refus)."""

    chat: Callable[[Contact, dict], None] = _noop
    offer: Callable[[Contact, str, str], str | None] = lambda contact, share_id, name: None
    sync_request: Callable[[Share, Contact], bool] = lambda share, contact: False
    conflict: Callable[[Share, ps.Conflict], str] = lambda share, conflict: "skip"
    confirm: Callable[[Share, ps.Plan], bool] = lambda share, plan: not plan.needs_delete_confirmation
    sync_event: Callable[[Share, str, dict], None] = _noop
    sync_done: Callable[[Share, ps.Result], None] = _noop
    session: Callable[[Contact, bool], None] = _noop
    log: Callable[[str], None] = _noop


def address_allowed(host: str, allow_public: bool) -> bool:
    """Toutes les adresses auxquelles `host` se résout doivent être privées / Tailscale / locales (sauf réglage)."""
    if allow_public:
        return True
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    addresses = {info[4][0] for info in infos}
    return bool(addresses) and all(net.is_allowed_address(a) for a in addresses)


class P2PService:
    def __init__(self, store: P2PStore, identity: Identity, hooks: Hooks | None = None, port: int | None = None):
        self.store, self.identity = store, identity
        self.hooks = hooks or Hooks()
        self._port_override = port
        self.port = 0
        self.last_error = ""
        self._server: socket.socket | None = None
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        self._pending = threading.BoundedSemaphore(MAX_PENDING_HANDSHAKES)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._auto_last: dict[str, float] = {}
        self.fast_ping = False

    # ── cycle de vie ─────────────────────────────────────────────────────────
    def start(self) -> bool:
        """Démarre l'écoute. Faux (et `last_error` renseigné) si le port est occupé."""
        if self._server is not None:
            return True
        port = self._port_override if self._port_override is not None else self.store.settings()["port"]
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind(("0.0.0.0", port))
            server.listen(8)
        except OSError as exc:
            server.close()
            self.last_error = f"Écoute impossible sur le port {port} : {exc}"
            return False
        server.settimeout(0.5)
        self._server, self.port, self.last_error = server, server.getsockname()[1], ""
        self._stop.clear()
        for target in (self._accept_loop, self._auto_loop):
            thread = threading.Thread(target=target, name="p2p-service", daemon=True)
            thread.start()
            self._threads.append(thread)
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._server is not None:
            with contextlib.suppress(OSError):
                self._server.close()
            self._server = None
        for session in list(self._sessions.values()):
            session.close()
        for thread in self._threads:
            thread.join(2)
        self._threads.clear()

    # ── sessions ─────────────────────────────────────────────────────────────
    def session(self, pub: str) -> Session | None:
        with self._lock:
            session = self._sessions.get(pub)
        return session if session and session.open else None

    def online(self) -> list[str]:
        with self._lock:
            return [pub for pub, s in self._sessions.items() if s.open]

    def _register(self, session: Session) -> None:
        if self._stop.is_set():                       # arrêt en cours : ne jamais laisser une session s'ouvrir après stop()
            session.channel.close()
            return
        with self._lock:
            old = self._sessions.get(session.peer_pub)
            self._sessions[session.peer_pub] = session
        if old is not None and old is not session:
            old.close()
        self.store.update_contact(session.peer_pub, last_seen=time.time(), remote_name=session.channel.peer_name)
        session.start()
        self.hooks.session(session.contact, True)

    def _session_closed(self, session: Session) -> None:
        with self._lock:
            if self._sessions.get(session.peer_pub) is session:
                del self._sessions[session.peer_pub]
            else:
                return
        self.hooks.session(session.contact, False)

    # ── connexion sortante ───────────────────────────────────────────────────
    def connect(self, contact: Contact | str) -> Session:
        contact = self.store.contact(contact) if isinstance(contact, str) else contact
        if contact is None:
            raise SessionError("Contact inconnu.")
        existing = self.session(contact.pub)
        if existing:
            return existing
        if len(self.online()) >= MAX_SESSIONS:
            raise SessionError("Trop de sessions ouvertes.")
        try:
            host, port = parse_address(contact.address)
        except ValueError as exc:
            raise SessionError(f"Adresse du contact invalide ou absente ({exc}).") from exc
        if not address_allowed(host, self.store.settings()["allow_public"]):
            raise SessionError("Adresse refusée : seules les adresses privées, Tailscale et locales sont autorisées "
                               "(réglage « autoriser les adresses publiques » pour les autres).")
        try:
            sock = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            raise SessionError(f"Contact injoignable ({exc}).") from exc
        try:
            chan = handshake_initiator(sock, self.identity, contact.public)
        except HandshakeError as exc:
            raise SessionError(str(exc)) from exc
        session = Session(self, chan, self.store.contact(contact.pub) or contact, outgoing=True)
        self._register(session)
        return session

    # ── connexions entrantes ─────────────────────────────────────────────────
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            server = self._server
            if server is None:
                return
            try:
                sock, addr = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not self._pending.acquire(blocking=False):             # trop de poignées de main en cours : on laisse tomber
                sock.close()
                continue
            threading.Thread(target=self._handle_incoming, args=(sock, addr[0]), name="p2p-incoming", daemon=True).start()

    def _handle_incoming(self, sock: socket.socket, source: str) -> None:
        try:
            if not (self.store.settings()["allow_public"] or net.is_allowed_address(source)):
                sock.close()
                return
            if len(self.online()) >= MAX_SESSIONS:
                sock.close()
                return
            known: dict[str, Contact] = {}

            def accept(public: bytes, _name: str) -> bool:
                contact = self.store.contact(public)
                if contact is None:
                    return False
                known["c"] = contact
                return True

            try:
                chan = handshake_responder(sock, self.identity, accept)
            except HandshakeError as exc:
                self.hooks.log(f"P2P : connexion refusée depuis {source} ({exc})")
                return
            self._register(Session(self, chan, known["c"], outgoing=False))
        finally:
            self._pending.release()

    # ── synchronisation automatique ──────────────────────────────────────────
    def _auto_loop(self) -> None:
        while not self._stop.wait(0.5 if self.fast_ping else 5.0):
            for pub in self.online():
                session = self.session(pub)
                if session is None or session.busy:
                    continue
                for share in self.store.shares(pub):
                    key = share.id
                    if share.mode != "auto" or time.monotonic() - self._auto_last.get(key, -1e9) < (
                            1.0 if self.fast_ping else AUTO_SYNC_EVERY):
                        continue
                    self._auto_last[key] = time.monotonic()
                    session.sync(share.id)
                    break

    # ── actions de haut niveau ───────────────────────────────────────────────
    def share_project(self, contact_pub: str, path: str, name: str, mode: str = "manual", strategy: str = "ask") -> Share:
        """Crée le partage ici et le propose au contact (il doit être en ligne et accepter)."""
        session = self.session(contact_pub)
        if session is None:
            raise SessionError("Le contact doit être en ligne pour accepter le partage.")
        if not Path(path).is_dir():
            raise SessionError("Dossier du projet introuvable.")
        share = self.store.add_share(contact_pub, path, name, mode=mode, strategy=strategy)
        try:
            accepted = session.offer_share(share).result(timeout=700)
        except Exception:
            self.store.remove_share(share.id)
            raise
        if not accepted:
            self.store.remove_share(share.id)
            raise SessionError("Le contact a refusé le partage.")
        return share

    def incomplete_shares(self) -> list[Share]:
        """Partages dont la dernière synchronisation n'a pas fini (à signaler à l'utilisateur au démarrage)."""
        found = []
        for share in self.store.shares():
            state = ps.State(self.store.share_state_dir(share.id))
            if state.incomplete() or share.status == "incomplete":
                found.append(share)
        return found

    def rollback_share(self, share_id: str) -> tuple[int, int]:
        share = self.store.share(share_id)
        if share is None:
            raise SessionError("Partage inconnu.")
        session = self.session(share.contact)
        if session is not None and session.busy:
            raise SessionError("Une synchronisation est en cours.")
        restored = ps.rollback(ps.State(self.store.share_state_dir(share_id)), Path(share.path))
        self.store.update_share(share_id, status="rolled_back", detail="Retour à l'état d'avant la dernière synchronisation.")
        return restored

