"""
Voktora — p2p.session
Une connexion établie avec un contact : discussion, propositions de partage, synchronisation de projet.

Trois fils par session : lecture (répond aux PING, remet la discussion à l'interface au fil de l'eau, met en file les
autres messages), battement (PING régulier, la connexion ne meurt donc pas pendant qu'un humain réfléchit) et
boucle de traitement (offres de partage, demandes de synchronisation, tâches demandées par l'interface).
La discussion ne passe que par cette connexion : si l'un des deux est hors ligne, rien n'est mis en attente.
"""

from __future__ import annotations

import contextlib
import json
import queue
import secrets
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING

from . import projectsync as ps
from .channel import Channel, ChannelClosed
from .store import Contact, Share

if TYPE_CHECKING:
    from .service import P2PService

T_CHAT, T_PING, T_PONG = 1, 2, 3
T_OFFER, T_OFFER_OK, T_OFFER_NO = 10, 11, 12
T_SYNC_REQ, T_SYNC_OK, T_SYNC_NO = 20, 21, 22
PING_EVERY = 25.0
ANSWER_TIMEOUT = 600.0                 # temps laissé à l'autre personne pour accepter une offre ou une synchronisation
MAX_CHAT = 8000
_CLOSED = object()


class SessionError(Exception):
    """Opération impossible dans l'état actuel (hors ligne, refus, partage inconnu)."""


def _doc(payload: bytes) -> dict:
    try:
        doc = json.loads(payload)
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


class SessionLink:
    """Adaptateur pour le moteur de synchronisation : ne laisse passer que les messages de synchronisation."""

    def __init__(self, session: Session):
        self.s = session

    def send(self, kind: int, payload: bytes = b"") -> None:
        self.s.channel.send(kind, payload)

    def recv(self, timeout: float | None = None) -> tuple[int, bytes]:
        limit = time.monotonic() + (timeout or 120.0)
        while True:
            try:
                item = self.s._msgs.get(timeout=max(0.05, min(1.0, limit - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= limit:
                    raise ChannelClosed("délai dépassé en attendant le pair") from None
                continue
            if item is _CLOSED:
                self.s._msgs.put(_CLOSED)
                raise ChannelClosed("connexion fermée")
            kind, payload = item
            if kind in (ps.M_MANIFEST, ps.M_READY, ps.M_PULL_BEGIN, ps.M_WANT, ps.M_FILE, ps.M_DATA, ps.M_END,
                        ps.M_PULL_END, ps.M_FINAL, ps.M_ABORT):
                return kind, payload
            # un autre message (demande, offre…) arrivé pendant la synchronisation : traité après


class Session:
    def __init__(self, service: P2PService, channel: Channel, contact: Contact, outgoing: bool):
        self.service, self.channel, self.contact, self.outgoing = service, channel, contact, outgoing
        self._msgs: queue.Queue = queue.Queue()
        self._tasks: queue.Queue = queue.Queue()
        self.open = True
        self._syncing: str | None = None
        self.started = time.time()
        self._threads = [threading.Thread(target=self._read_loop, name="p2p-read", daemon=True),
                         threading.Thread(target=self._keepalive, name="p2p-ping", daemon=True),
                         threading.Thread(target=self._loop, name="p2p-loop", daemon=True)]

    # ── cycle de vie ─────────────────────────────────────────────────────────
    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def close(self) -> None:
        if not self.open:
            return
        self.open = False
        self.channel.close()
        self._msgs.put(_CLOSED)
        self.service._session_closed(self)

    @property
    def peer_pub(self) -> str:
        return self.contact.pub

    @property
    def busy(self) -> bool:
        return self._syncing is not None

    def _read_loop(self) -> None:
        while self.open:
            try:
                kind, payload = self.channel.recv()
            except ChannelClosed:
                break
            if kind == T_PING:
                with contextlib.suppress(ChannelClosed):
                    self.channel.send(T_PONG)
            elif kind == T_PONG:
                continue
            elif kind == T_CHAT:
                self._on_chat(payload)
            else:
                self._msgs.put((kind, payload))
        self.close()

    def _keepalive(self) -> None:
        while self.open:
            time.sleep(PING_EVERY if not getattr(self.service, "fast_ping", False) else 0.2)
            with contextlib.suppress(ChannelClosed):
                if self.open:
                    self.channel.send(T_PING)

    # ── discussion ───────────────────────────────────────────────────────────
    def _on_chat(self, payload: bytes) -> None:
        doc = _doc(payload)
        text = doc.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        entry = self.service.store.append_chat(self.peer_pub, False, text[:MAX_CHAT], msg_id=str(doc.get("id", ""))[:32])
        self.service.hooks.chat(self.contact, entry)

    def send_chat(self, text: str) -> dict:
        text = text.strip()[:MAX_CHAT]
        if not text:
            raise SessionError("Message vide.")
        if not self.open:
            raise SessionError("Contact hors ligne : la discussion chiffrée ne fonctionne que si vous êtes connectés tous les deux.")
        msg_id = secrets.token_hex(6)
        try:
            self.channel.send(T_CHAT, json.dumps({"id": msg_id, "text": text}).encode())
        except ChannelClosed as exc:
            self.close()
            raise SessionError("Contact hors ligne.") from exc
        return self.service.store.append_chat(self.peer_pub, True, text, msg_id=msg_id)

    # ── tâches de l'interface ────────────────────────────────────────────────
    def submit(self, fn) -> Future:
        future: Future = Future()
        if not self.open:
            future.set_exception(SessionError("Contact hors ligne."))
            return future
        self._tasks.put((fn, future))
        return future

    def offer_share(self, share: Share) -> Future:
        return self.submit(lambda: self._offer(share))

    def sync(self, share_id: str, cancel: threading.Event | None = None) -> Future:
        return self.submit(lambda: self._request_sync(share_id, cancel))

    # ── boucle ───────────────────────────────────────────────────────────────
    def _loop(self) -> None:
        while self.open:
            try:
                fn, future = self._tasks.get_nowait()
            except queue.Empty:
                pass
            else:
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(fn())
                    except BaseException as exc:                    # noqa: BLE001 — remis à l'appelant
                        future.set_exception(exc)
                continue
            try:
                item = self._msgs.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is _CLOSED:
                break
            kind, payload = item
            try:
                self._handle(kind, _doc(payload))
            except ChannelClosed:
                break
            except Exception as exc:                                # noqa: BLE001 — une erreur ne doit pas tuer la session
                self.service.hooks.log(f"P2P : erreur de traitement ({exc})")
        self.close()
        while True:                                                  # tâches en attente : échec propre
            try:
                _fn, future = self._tasks.get_nowait()
            except queue.Empty:
                break
            if not future.done():
                future.set_exception(SessionError("Contact hors ligne."))

    def _handle(self, kind: int, doc: dict) -> None:
        if kind == T_OFFER:
            self._on_offer(doc)
        elif kind == T_SYNC_REQ:
            self._on_sync_request(doc)
        # T_OFFER_OK / T_OFFER_NO / T_SYNC_OK / T_SYNC_NO sans demande en cours : ignorés

    # ── partage de projet ────────────────────────────────────────────────────
    def _offer(self, share: Share) -> bool:
        self.channel.send(T_OFFER, json.dumps({"id": share.id, "name": share.name}).encode())
        kind, _doc_ = self._await((T_OFFER_OK, T_OFFER_NO), share.id)
        return kind == T_OFFER_OK

    def _on_offer(self, doc: dict) -> None:
        share_id, name = str(doc.get("id", "")), str(doc.get("name", ""))[:80]
        if not share_id.isalnum() or len(share_id) > 32 or not name:
            return
        existing = self.service.store.share(share_id)
        if existing and existing.contact == self.peer_pub:
            self.channel.send(T_OFFER_OK, json.dumps({"id": share_id}).encode())
            return
        path = self.service.hooks.offer(self.contact, share_id, name)
        if path and not existing:
            self.service.store.add_share(self.peer_pub, str(path), name, share_id=share_id)
            self.channel.send(T_OFFER_OK, json.dumps({"id": share_id}).encode())
        else:
            self.channel.send(T_OFFER_NO, json.dumps({"id": share_id}).encode())

    def _await(self, kinds: tuple[int, ...], key: str, key_name: str = "id", timeout: float = ANSWER_TIMEOUT):
        """Attend une réponse ; une demande de synchronisation croisée est départagée par la clé publique."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.open:
                raise SessionError("Contact hors ligne.")
            try:
                item = self._msgs.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is _CLOSED:
                self._msgs.put(_CLOSED)
                raise SessionError("Contact hors ligne.")
            kind, payload = item
            doc = _doc(payload)
            if kind in kinds and doc.get(key_name) == key:
                return kind, doc
            if kind == T_SYNC_REQ and key_name == "share" and doc.get("share") == key:
                if self.service.identity.public < self.contact.public:
                    continue                                          # je gagne : il acceptera MA demande
                self._on_sync_request(doc)                            # je perds : j'accepte la sienne et je réponds
                raise SessionError("La synchronisation a été lancée par l'autre côté.")
            self._msgs.put((kind, payload)) if kind not in (T_SYNC_REQ, T_OFFER) else self._defer(kind, doc)
        raise SessionError("Pas de réponse du contact.")

    def _defer(self, kind: int, doc: dict) -> None:
        if kind == T_OFFER:
            self._on_offer(doc)
        else:
            self._on_sync_request(doc)

    # ── synchronisation ──────────────────────────────────────────────────────
    def _share_for(self, share_id: str) -> Share | None:
        share = self.service.store.share(share_id) if share_id else None
        return share if share and share.contact == self.peer_pub else None

    def _request_sync(self, share_id: str, cancel: threading.Event | None) -> ps.Result:
        share = self._share_for(share_id)
        if share is None:
            raise SessionError("Ce projet n'est pas partagé avec ce contact.")
        if self._syncing:
            raise SessionError("Une synchronisation est déjà en cours.")
        for attempt in range(4):
            self.channel.send(T_SYNC_REQ, json.dumps({"share": share.id}).encode())
            kind, doc = self._await((T_SYNC_OK, T_SYNC_NO), share.id, key_name="share")
            if kind == T_SYNC_OK:
                return self._run_sync(share, initiator=True, cancel=cancel)
            reason = str(doc.get("reason", "sans raison donnée"))
            if "déjà en cours" in reason and attempt < 3:          # l'autre côté termine encore la précédente : on patiente
                time.sleep(0.5)
                continue
            raise SessionError(f"Synchronisation refusée : {reason}")
        raise SessionError("Synchronisation refusée.")

    def _on_sync_request(self, doc: dict) -> None:
        share = self._share_for(str(doc.get("share", "")))
        reply = {"share": doc.get("share")}
        if share is None:
            self.channel.send(T_SYNC_NO, json.dumps({**reply, "reason": "projet inconnu de l'autre côté"}).encode())
            return
        if self._syncing:
            self.channel.send(T_SYNC_NO, json.dumps({**reply, "reason": "synchronisation déjà en cours"}).encode())
            return
        if share.mode != "auto" and not self.service.hooks.sync_request(share, self.contact):
            self.channel.send(T_SYNC_NO, json.dumps({**reply, "reason": "refusée"}).encode())
            return
        self.channel.send(T_SYNC_OK, json.dumps(reply).encode())
        self._run_sync(share, initiator=False, cancel=None)

    def _run_sync(self, share: Share, initiator: bool, cancel: threading.Event | None) -> ps.Result:
        svc, hooks = self.service, self.service.hooks
        self._syncing = share.id
        svc.store.update_share(share.id, status="incomplete", detail="synchronisation en cours")
        callbacks = ps.Callbacks(
            event=lambda stage, info: hooks.sync_event(share, stage, info),
            decide=lambda conflict: hooks.conflict(share, conflict),
            confirm=lambda plan: hooks.confirm(share, plan))
        try:
            result = ps.sync_share(Path(share.path), svc.store.share_state_dir(share.id), SessionLink(self), initiator,
                                   ps.Options(strategy=share.strategy), self.contact.remote_name or self.contact.label,
                                   callbacks, cancel)
        finally:
            self._syncing = None
        status = {"synced": "synced", "differences": "differences", "declined": share.status if share.status != "incomplete" else "synced",
                  "cancelled": "incomplete", "incomplete": "incomplete"}.get(result.status, "error")
        if result.status == "declined":
            status = "synced" if share.last_sync else "new"
        svc.store.update_share(share.id, status=status, detail=result.message[:300],
                               **({"last_sync": time.time()} if result.status in ("synced", "differences") else {}))
        hooks.sync_done(share, result)
        return result

