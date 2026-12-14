"""
Voktora — sync.service
Orchestration : serveur local, surveillance des pairs (uniquement sur le même réseau), synchronisation
automatique, statuts en pourcentage, reprise après extinction.

Qui démarre ? Un PC secondaire se synchronise vers le principal dès qu'il le voit ; le principal peut demander
à un secondaire de le faire (`request-sync`). Si l'un des deux s'éteint ou perd le réseau, la passe s'arrête
(`paused`), l'état déjà échangé est conservé et tout reprend au prochain passage réussi de la surveillance.
"""

from __future__ import annotations

import collections
import contextlib
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import net, secure
from .client import ConfigMismatch, RemoteError, RemoteStore, pair
from .confsync import ConfigSync
from .control import SyncController
from .engine import DEL_LOCAL, PULL, Cancelled, PeerGone, Plan, Suspended, SyncEngine, SyncError
from .groupsync import GroupSync
from .server import HandlerError, SyncServer
from .settings import DEFAULT_PORT, SyncSettings
from .store import ConfigIO, LocalStore

OFFLINE, ONLINE, SYNCING, DONE, DECISION, PAUSED, ERROR, IDLE = (
    "offline", "online", "syncing", "done", "decision", "paused", "error", "idle")
BLOCKED, STOPPED = "blocked", "stopped"          # 1.1.4 : configuration différente / arrêtée par l'utilisateur
INVITE_TTL = 600.0

STOP_JOIN_SECONDS = 1.0


class SyncService:
    def __init__(self, data_dir: Path, config_io: ConfigIO, extras: dict[str, Path] | None = None):
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "sync"
        self.settings = SyncSettings(self.dir)
        self.store = LocalStore(self.settings, config_io, self.dir / "state", extras)
        self.control = SyncController(hold_seconds=float(self.settings["pause_hold"] or 300))
        self.groups = GroupSync(self)
        self.cfg = ConfigSync(self)
        self._suspended: set[str] = set()
        self._overwrite_wait: dict[str, list[str]] = {}
        self.control.add_cleanup(self._after_stop)
        self.control.listeners.append(self._on_control_state)
        self.server = SyncServer(self.settings, self.store, self._own_status, self._request_from_peer, self.is_busy, self)
        self.listeners: list[Callable[[dict], None]] = []
        self.status: dict[str, dict] = {}
        self._own = {"state": IDLE, "percent": 0, "detail": ""}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._run = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pending: dict[str, Plan] = {}
        self._requested: set[str] = set()
        self._cancel_flag = threading.Event()
        self.last_dry_run: dict[str, dict] = {}
        self.event_hook = None        # (nom, dict) -> None : événements pour les plugins (branché par l'interface)
        self._tick = 0
        self.logs: collections.deque[str] = collections.deque(maxlen=400)
        self.log_total = 0                       # nombre total de lignes émises (l'interface n'ajoute que les nouvelles)
        self._log_path = self.dir / "sync.log"
        self._emit_lock = threading.Lock()
        self._last_emit = 0.0
        self._emit_timer: threading.Timer | None = None

    # ── statut ───────────────────────────────────────────────────────────────

    def add_listener(self, fn: Callable[[dict], None]) -> None:
        self.listeners.append(fn)

    def snapshot(self) -> dict:
        group = self.groups.state
        return {"enabled": self.settings["enabled"], "device_id": self.settings.device_id,
                "primary_id": self.settings["primary_id"], "own": dict(self._own),
                "control": self.control.snapshot(), "group": group.to_dict(),
                "roles": {pid: self.groups.role_of(pid) for pid in [self.settings.device_id, *[p["id"] for p in self.settings["peers"]]]},
                "config": self._config_snapshot(),
                "port": self.server.port, "log": list(self.logs)[-120:], "log_total": self.log_total,
                "log_enabled": bool(self.settings["log_enabled"]),
                "peers": {k: dict(v) for k, v in self.status.items()}}

    QUIET_PREFIXES = ("Début", "Autre PC", "Analyse terminée", "Application", "Reprise", "Terminé", "Erreur", "Pause",
                      "Attention", "Connexion instable", "Plus de contact", "Contact établi", "À l'écoute", "Le port",
                      "Synchronisation arrêtée", "Refusé", "Nouveau port", "Impossible")

    def log(self, text: str, peer_id: str = "", detail: bool = False, important: bool = False) -> None:
        """Journal lisible (interface + fichier `sync/sync.log`, tourné à 1 Mo). Désactivable ; trois niveaux :
        essentiel / par projet / par fichier. Les erreurs sont toujours gardées en mémoire."""
        s = self.settings
        import devmon
        devmon.note(text, cat="sync", sev="info", need="normal" if important else ("trace" if detail else "verbose"), src="sync")
        level = s["log_level"]
        if not s["log_enabled"] and not important:
            return
        if detail and level != "detailed" and not important:
            return
        if level == "quiet" and not important and not text.startswith(self.QUIET_PREFIXES):
            return
        name = (s.peer(peer_id) or {}).get("name", "") if peer_id else ""
        line = f"{time.strftime('%H:%M:%S')}  {('[' + name + '] ') if name else ''}{text}"
        self.logs.append(line)
        self.log_total += 1
        if s["log_enabled"]:
            self._write_log_file(line)
        self._emit()

    def _write_log_file(self, line: str) -> None:
        with contextlib.suppress(OSError):
            self.dir.mkdir(parents=True, exist_ok=True)
            if self._log_path.exists() and self._log_path.stat().st_size > 1_000_000:
                self._log_path.replace(self._log_path.with_suffix(".log.1"))
            with open(self._log_path, "a", encoding="utf-8") as handle:
                handle.write(time.strftime("%Y-%m-%d ") + line + "\n")

    def clear_log(self) -> None:
        """Vide le journal (mémoire et fichiers)."""
        self.logs.clear()
        self.log_total += 1
        for path in (self._log_path, self._log_path.with_suffix(".log.1")):
            with contextlib.suppress(OSError):
                path.unlink()
        self._emit(force=True)

    def _emit(self, force: bool = False) -> None:
        """Prévient les écouteurs (interface). Regroupé : au plus un envoi par intervalle (selon le profil de
        performance), pour ne jamais saturer l'interface — un dernier envoi est toujours programmé."""
        interval = self.settings.performance_profile()["ui_ms"] / 1000
        with self._emit_lock:
            now = time.monotonic()
            if not force and now - self._last_emit < interval:
                if self._emit_timer is None:
                    self._emit_timer = threading.Timer(interval, lambda: self._emit(force=True))
                    self._emit_timer.daemon = True
                    self._emit_timer.start()
                return
            self._last_emit = now
            self._emit_timer = None
        snap = self.snapshot()
        for fn in list(self.listeners):
            with contextlib.suppress(Exception):
                fn(snap)

    def _set(self, peer_id: str, **fields) -> None:
        peer = self.settings.peer(peer_id) or {}
        entry = self.status.setdefault(peer_id, {"name": peer.get("name", peer_id), "state": OFFLINE, "percent": 0,
                                                  "detail": "", "last_sync": 0.0, "summary": "", "remote": {}})
        entry["name"] = peer.get("name", entry["name"])
        changed_state = "state" in fields and fields["state"] != entry.get("state")
        entry.update(fields)
        self._emit(force=changed_state)

    def _own_status(self) -> dict:
        return dict(self._own)

    def is_busy(self) -> bool:
        return self._run.locked()

    def peer_is_primary(self, peer_id: str) -> bool:
        return self.groups.effective_primary() == peer_id

    def is_primary_effective(self) -> bool:
        """Ce PC gagne-t-il les conflits ? (le chef en mode dirigé, sinon le principal)"""
        return self.groups.effective_primary() == self.settings.device_id

    def _config_snapshot(self) -> dict:
        try:
            info = self.cfg.local_info()
        except Exception:  # noqa: BLE001 — l'état ne doit jamais empêcher l'affichage
            return {"error": True}
        ref = self.cfg.ref()
        return {"rev": info.rev, "ref": ref.to_dict() if ref else None, "applied_rev": info.applied_rev,
                "inbox": self.cfg.inbox(), "requests": self.cfg.requests(), "proposals": self.groups.pending_incoming(),
                "queued": {pid: self.queued_conflicts(pid) for pid in self._overwrite_wait}, "gate": bool(self.settings["config_gate"])}

    # ── interface « étendue » appelée par le serveur (config, rôles, contrôle) ──

    def hello_config(self) -> dict:
        return self.cfg.hello_info()

    def group_dict(self) -> dict:
        return self.groups.group_dict()

    def check_lock(self, device: str, body: dict) -> None:
        if self.control.paused:
            raise HandlerError(423, "ce PC est en pause : reprenez la synchronisation")
        self.cfg.check_lock(device, body)

    def pack_for(self, device: str) -> dict:
        return self.cfg.pack_for(device)

    def on_config_push(self, device: str, body: dict) -> dict:
        return self.cfg.on_push(device, body)

    def on_config_request(self, device: str, body: dict) -> dict:
        return self.cfg.on_request(device, body)

    def on_roles_propose(self, device: str, body: dict) -> dict:
        return self.groups.on_propose(device, body)

    def on_roles_accept(self, device: str, body: dict) -> dict:
        return self.groups.on_accept(device, body)

    # ── pause / reprise / stop (1.1.4) ───────────────────────────────────────

    def pause(self) -> bool:
        """Suspend les cycles et les transferts, état conservé (reprise exacte avec `resume()`)."""
        if not self.control.pause():
            return False
        self.log("Pause : transferts et cycles suspendus, l'état est conservé", important=True)
        return True

    def resume(self) -> bool:
        if not self.control.resume():
            return False
        self.log("Reprise de la synchronisation", important=True)
        for pid in sorted(self._suspended):
            self._suspended.discard(pid)
            threading.Thread(target=self.sync_peer, args=(pid,), daemon=True, name="voktora-sync-resume").start()
        self._wake.set()
        return True

    def _on_control_state(self, state: str) -> None:
        from .control import PAUSED as C_PAUSED
        if state == C_PAUSED:
            for pid, entry in list(self.status.items()):
                if entry.get("state") == SYNCING:
                    self._set(pid, state=PAUSED, detail="en pause — reprendra exactement là où elle s'est arrêtée")
        self._emit(force=True)

    def _after_stop(self) -> None:
        """Nettoyage d'un Stop : aucun fichier partiel, plus de verrou, états « arrêtée »."""
        self.server.session.release(self.server.session.owner)
        with contextlib.suppress(Exception):
            self.store.purge_partials(max_age=0)
        self._own = {"state": IDLE, "percent": 0, "detail": ""}
        for pid, entry in list(self.status.items()):
            if entry.get("state") in (SYNCING, PAUSED, BLOCKED, DECISION):
                self._set(pid, state=STOPPED, detail="synchronisation arrêtée")
        self._suspended.clear()

    def queued_conflicts(self, peer_id: str) -> list[str]:
        import json
        try:
            return list(json.loads((self.dir / "state" / f"queue-{peer_id[:16]}.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    # ── cycle de vie ─────────────────────────────────────────────────────────

    def start(self) -> None:
        if not self.settings["enabled"] or self._thread:
            return
        with contextlib.suppress(OSError):
            self.store.purge_trash()
        if not self._start_server():
            return
        self._stop.clear()
        self.control.start()
        self._thread = threading.Thread(target=self._loop, name="voktora-sync", daemon=True)
        self._thread.start()

    def _start_server(self) -> bool:
        """Ouvre le port d'écoute ; s'il est pris, en choisit un libre tout seul (les pairs le retrouvent)."""
        wanted = int(self.settings["port"] or DEFAULT_PORT)
        candidates = [wanted] + ([p for p in range(DEFAULT_PORT, DEFAULT_PORT + 20) if p != wanted] + [0]
                                 if self.settings["port_auto"] else [])
        last: OSError | None = None
        for port in candidates:
            try:
                self.server = SyncServer(self.settings, self.store, self._own_status, self._request_from_peer,
                                         self.is_busy, self)
                actual = self.server.start(port=port)
            except OSError as exc:
                last = exc
                continue
            if actual != wanted:
                self.log(f"Le port {wanted} était occupé : écoute sur le port {actual} (les autres PC le retrouvent seuls).")
                self.settings["port"] = actual
                self.settings.save()
            else:
                self.log(f"À l'écoute sur le port {actual} (réseaux autorisés : LAN privé et Tailscale).")
            return True
        self._own = {"state": ERROR, "percent": 0, "detail": f"aucun port disponible ({last})"}
        self.log(f"Impossible d'ouvrir un port d'écoute : {last}")
        return False

    def stop(self) -> None:
        """Stop : annule les transferts en cours, ferme connexions et serveur, ne laisse ni fichier partiel ni verrou ;
        l'état redevient « arrêtée »."""
        self._stop.set()
        self._cancel_flag.set()
        self.control.stop()                   # lance aussi `_after_stop` (purge des partiels notés au journal)
        self._wake.set()
        self.server.stop()
        if self._thread and self._thread is not threading.current_thread():
            # Attente bornée : le thread est « daemon » et ses fichiers partiels sont au journal.
            self._thread.join(timeout=STOP_JOIN_SECONDS)
        self._thread = None

    def restart(self) -> None:
        self.stop()
        self._cancel_flag.clear()
        self.start()

    def refresh_now(self) -> None:
        self._wake.set()

    def cancel(self) -> None:
        self._cancel_flag.set()

    # ── boucle de surveillance ───────────────────────────────────────────────

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._tick += 1
            with contextlib.suppress(Exception):
                self._scan(sync_allowed=not self.control.paused)
            self._wake.wait(max(5, int(self.settings["interval"])))
            self._wake.clear()

    def _scan(self, sync_allowed: bool = True) -> None:
        for peer in list(self.settings["peers"]):
            if self._stop.is_set():
                return
            pid = peer["id"]
            if not net.same_network(peer["host"]):
                self._set(pid, state=OFFLINE, detail="pas sur le même réseau (LAN / Tailscale)", remote={})
                continue
            remote = self._remote(peer)
            try:
                info = self._hello(peer, remote)
            except (ConnectionError, RemoteError) as exc:
                if self.status.get(pid, {}).get("state") not in (OFFLINE,):
                    self.log(f"Plus de contact : {exc}", pid)
                self._set(pid, state=OFFLINE, detail=f"éteint ou injoignable ({exc})", remote={})
                continue
            current = self.status.get(pid, {})
            keep = current.get("state") in (DECISION, SYNCING)
            gate = self.cfg.gate(pid, info)
            if not gate.ok and not keep:
                self._blocked(pid, gate)
                continue
            self.control.unblock(pid)
            if current.get("state") == BLOCKED:
                current = {}
            self._set(pid, remote=info.get("status", {}), reachable=True,
                      **({} if keep or current.get("state") == PAUSED else {"state": ONLINE, "detail": "connecté"}))
            if not sync_allowed or not self.settings["auto"] or keep or self._run.locked():
                continue
            group = self.groups.state
            if group.directed and self.settings.device_id != group.leader_id and pid != group.leader_id:
                continue                                  # mode dirigé : les suiveurs ne se synchronisent qu'avec le chef
            if pid in self._requested or not self.is_primary_effective() or self._tick % 4 == 0:
                self._requested.discard(pid)
                if not self.is_primary_effective():
                    self.sync_peer(pid)
                elif not info.get("busy"):
                    with contextlib.suppress(ConnectionError, RemoteError):
                        remote.request_sync()

    def _hello(self, peer: dict, remote: RemoteStore) -> dict:
        """Prend des nouvelles du pair ; si son port a changé, le retrouve et mémorise le nouveau."""
        try:
            info = remote.hello()
        except ConnectionError:
            found = self._discover_port(peer)
            if not found:
                raise
            remote = self._remote(peer)
            info = remote.hello()
        if info.get("port") and int(info["port"]) != int(peer["port"]):
            self._remember_port(peer, int(info["port"]))
        if isinstance(info.get("group"), dict):
            self.groups.adopt(info["group"], via=peer["id"])         # état d'époque supérieure et autorisé : adopté
        was = self.status.get(peer["id"], {}).get("state")
        if was in (None, OFFLINE):
            self.log(f"Contact établi ({info.get('rtt_ms', '?')} ms)", peer["id"])
        return info

    def _remember_port(self, peer: dict, port: int) -> None:
        if port != peer["port"]:
            self.log(f"Nouveau port de l'autre PC : {port}", peer["id"])
            peer["port"] = port
            self.settings.save()

    def _discover_port(self, peer: dict) -> bool:
        """Le pair a peut-être changé de port (le sien était occupé) : on essaie la plage habituelle."""
        for port in range(DEFAULT_PORT, DEFAULT_PORT + 20):
            if port == peer["port"] or self._stop.is_set():
                continue
            probe = RemoteStore(peer["host"], port, self.settings.device_id, self.settings.peer_secret(peer), timeout=1.2)
            try:
                if probe.hello().get("id") == peer["id"]:
                    self._remember_port(peer, port)
                    return True
            except (ConnectionError, RemoteError):
                continue
        return False

    def diagnose(self, peer_id: str) -> list[tuple[bool, str]]:
        """Test de connexion pas à pas, avec la cause probable à chaque échec (bouton « Tester la connexion »)."""
        import socket
        peer = self.settings.peer(peer_id)
        out: list[tuple[bool, str]] = []
        if not peer:
            return [(False, "PC inconnu : refaites l'appairage.")]
        host, port = peer["host"], int(peer["port"])
        ok = net.same_network(peer["host"])
        out.append((ok, f"Réseau : {host} " + ("est sur le même réseau (LAN / Tailscale)." if ok else
                    "n'est pas sur votre réseau : connectez les deux PC au même Wi-Fi ou à Tailscale (`tailscale up`).")))
        if not ok:
            return out
        started = time.monotonic()
        try:
            socket.create_connection((host, port), timeout=4).close()
            out.append((True, f"Port {port} ouvert ({int((time.monotonic() - started) * 1000)} ms)."))
        except OSError as exc:
            found = self._discover_port(peer)
            if found:
                out.append((True, f"Le port avait changé : retrouvé sur {peer['port']}."))
            else:
                out.append((False, f"Port {port} injoignable ({exc}). L'autre PC est-il allumé avec Voktora ouvert ? "
                                   "Pare-feu : autorisez le port TCP (ex. `sudo firewall-cmd --add-port=47821/tcp` sous Fedora, "
                                   "`sudo ufw allow 47821/tcp` sous Ubuntu/Arch)."))
                return out
        remote = self._remote(peer)
        try:
            info = remote.hello()
        except RemoteError as exc:
            hint = ""
            if "horloge" in str(exc):
                hint = " → l'heure des deux PC diffère de plus de 2 minutes : activez la synchronisation automatique de l'heure."
            elif exc.status == 401:
                hint = " → appairage périmé ou secret différent : supprimez le PC des deux côtés et refaites le code."
            out.append((False, f"Authentification refusée : {exc}{hint}"))
            return out
        except ConnectionError as exc:
            out.append((False, f"Connexion coupée pendant l'échange : {exc}"))
            return out
        skew = abs(float(info.get("time", time.time())) - time.time())
        out.append((True, f"Authentification OK, échange chiffré fonctionnel ({info.get('rtt_ms', '?')} ms)."))
        out.append((skew < 60, f"Horloge : écart de {skew:.0f} s" + ("." if skew < 60 else " (trop grand : réglez l'heure).")))
        out.append((not info.get("busy"), "L'autre PC est libre." if not info.get("busy") else "L'autre PC est occupé (réessayez dans un instant)."))
        return out

    def _remote(self, peer: dict) -> RemoteStore:
        return RemoteStore(peer["host"], peer["port"], self.settings.device_id, self.settings.peer_secret(peer))

    def _request_from_peer(self, device: str) -> bool:
        """Le PC principal nous demande de nous synchroniser."""
        if self._run.locked() or not self.settings["enabled"] or self.control.paused:
            return False
        self._requested.add(device)
        self._wake.set()
        return True

    # ── synchronisation ──────────────────────────────────────────────────────

    def _first_sync(self) -> str:
        return {"ask": "ask"}.get(self.settings["policy"], "primary")

    def _blocked(self, peer_id: str, gate) -> None:
        """Synchronisation bloquée : configuration différente (jamais de synchro silencieuse avec une config divergente)."""
        if self.status.get(peer_id, {}).get("state") != BLOCKED:
            self.log(f"Synchronisation bloquée : {gate.message}", peer_id, important=True)
        self.control.block(peer_id, gate.message)
        self._set(peer_id, state=BLOCKED, detail=gate.message, gate=gate.code, gate_actions=list(gate.actions))

    def confirm_overwrite(self, peer_id: str) -> None:
        """Mode dirigé : le suiveur confirme l'écrasement de ses modifications locales conflictuelles (sauvegardées)."""
        self._overwrite_wait.pop(peer_id, None)
        threading.Thread(target=self.sync_peer, args=(peer_id,), kwargs={"overwrite_ok": True}, daemon=True,
                         name="voktora-sync-overwrite").start()

    def sync_peer(self, peer_id: str, first_sync: str | None = None, full: bool = False,
                  dry_run: bool = False, overwrite_ok: bool = False) -> Plan | None:
        """Synchronise avec un pair (appelable depuis l'UI ou la surveillance). Retourne le plan exécuté,
        ou celui en attente d'une décision de l'utilisateur."""
        peer = self.settings.peer(peer_id)
        if not peer or not self._run.acquire(blocking=False):
            return None
        token = self.control.begin_run()
        if token is None:                                          # en pause : on ne démarre rien
            self._run.release()
            self.log("Synchronisation en pause : reprenez-la d'abord", peer_id)
            return None
        self._cancel_flag.clear()
        remote = self._remote(peer)
        locked = False
        plan = None
        started = time.monotonic()
        try:
            self._event("on_sync_start", peer=peer["name"], dry_run=dry_run)
            self._progress(peer_id, 0, f"Connexion à {peer['name']} ({peer['host']}:{peer['port']})…")
            self.log(f"Début de la synchronisation avec {peer['name']} ({'principal' if self.peer_is_primary(peer_id) else 'secondaire'})", peer_id)
            try:
                info = self._hello(peer, remote)
            except (ConnectionError, RemoteError) as exc:
                raise PeerGone(f"{peer['name']} est injoignable ({exc}). Utilisez « Tester la connexion » pour le détail.") from exc
            remote = self._remote(peer)              # le port a pu changer pendant la recherche
            remote.features = set(info.get("features", ()))        # delta / compression : pair 1.1.1+ seulement
            group = self.groups.state
            if group.directed and self.settings.device_id != group.leader_id and peer_id != group.leader_id:
                self.log("Mode dirigé : seul le chef synchronise avec les suiveurs", peer_id)
                return None
            gate = self.cfg.gate(peer_id, info)
            if not gate.ok:
                self._blocked(peer_id, gate)
                return None
            if gate.code == "unverifiable":
                self.log(f"Attention : {gate.message}", peer_id)
            self.control.unblock(peer_id)
            remote.lock_config = self.cfg.hello_info()
            self._progress(peer_id, 0, f"Connecté ({info.get('rtt_ms', '?')} ms) — réservation de {peer['name']}…")
            remote.lock()
            locked = True
            self.log("Autre PC réservé : aucune autre synchronisation ne peut l'écrire en même temps", peer_id)
            profile = self.settings.performance_profile()
            self.store.throttle = profile["pause"]
            with contextlib.suppress(Exception):
                self.store.sweep_partials()
            resume = self.resume_info(peer_id)
            fresh = bool(resume) and time.time() - resume.get("ts", 0) < 86400
            if fresh and not first_sync and resume.get("choice"):
                first_sync = resume["choice"]                       # choix déjà fait avant la coupure
            if not (fresh and resume.get("status") in ("interrupted", "running")) and not first_sync and not full \
                    and not dry_run and self._quick_unchanged(peer_id, remote):
                elapsed = time.monotonic() - started
                self.log(f"Déjà à jour (vérification rapide en {elapsed:.1f} s : aucun fichier modifié sur les deux PC)", peer_id)
                self._clear_resume(peer_id)
                self._event("on_sync_done", peer=peer["name"], summary="déjà à jour", errors=[], seconds=round(elapsed, 1),
                            quick=True)
                self._set(peer_id, state=DONE, percent=100, last_sync=time.time(), summary="déjà à jour",
                          detail=f"à jour (vérifié en {elapsed:.1f} s)")
                return None
            engine = SyncEngine(self.store, remote, peer_id, self.settings, self.dir / "state" / "base",
                                self.is_primary_effective(), lambda p, d: self._progress(peer_id, p, d),
                                lambda: self._cancel_flag.is_set() or self.control.cancelled(token), self.settings["device_name"],
                                lambda text, detail=False: self.log(text, peer_id, detail), peer["name"])
            engine.parallel, engine.scan_nice = profile["scans"], profile["nice"]
            engine.gate = lambda beat: self.control.checkpoint(token, beat)
            if fresh and resume.get("status") in ("interrupted", "running") and resume.get("total_weight"):
                engine.resume_weight = (int(resume.get("done_weight", 0)), int(resume.get("total_weight", 0)))
                self.log(f"Reprise de la synchronisation interrompue ({resume.get('done', 0)} action(s) déjà faites, "
                         f"{int(resume['done_weight'] * 100 / max(1, resume['total_weight']))} %) : seul le reste est refait", peer_id)
            engine.on_checkpoint = lambda dw, tw, n: self._save_resume(peer_id, status="running", done_weight=dw,
                                                                       total_weight=tw, done=n)
            engine.on_space_done = lambda sp, k, n: self._space_done(peer_id, sp, k, n)
            self.log(f"Mode {profile['mode']} : {profile['scans']} analyse(s) à la fois", peer_id, detail=True)
            plan = engine.plan(first_sync or self._first_sync())
            for warning in plan.warnings:
                self.log(f"Attention : {warning}", peer_id)
            if plan.needs_decision:
                self._pending[peer_id] = plan
                self.log(f"{sum(d.count for d in plan.decisions)} divergence(s) au premier échange : choix de la source demandé", peer_id)
                self._set(peer_id, state=DECISION, percent=0, summary=plan.summary(),
                          detail="les deux PC ont des contenus différents : choisissez la source")
                return plan
            if not dry_run and group.directed and self.settings.device_id != group.leader_id:
                overwrites = [a for a in plan.actions if a.note.startswith("conflit") and a.kind in (PULL, DEL_LOCAL)]
                if overwrites and not overwrite_ok:
                    names = [f"{a.space.split(':', 1)[-1]}/{a.rel}" for a in overwrites]
                    if self.settings["follower_conflicts"] == "queue":
                        plan.actions = [a for a in plan.actions if a not in overwrites]
                        self._overwrite_wait[peer_id] = names
                        self._save_queue(peer_id, names)
                        self.log(f"Mode dirigé : {len(names)} conflit(s) local(aux) mis en file (non écrasés)", peer_id, important=True)
                    else:
                        self._overwrite_wait[peer_id] = names
                        self._set(peer_id, state=DECISION, percent=0, summary=plan.summary(), overwrite=True,
                                  detail=f"mode dirigé : {len(names)} modification(s) locale(s) seront écrasées par celles du chef "
                                         "(copies conservées en .sync-conflict) — confirmation nécessaire")
                        return plan
            if dry_run:
                lines = self.describe_plan(plan)
                self.last_dry_run[peer_id] = {"ts": time.time(), "summary": plan.summary(), "lines": lines}
                self.log(f"Simulation : {plan.summary()} — rien n'a été modifié", peer_id)
                self._history_add(peer_id, peer["name"], "simulation", plan, time.monotonic() - started, [])
                self._set(peer_id, state=DONE, percent=100, summary=plan.summary(),
                          detail="simulation terminée : rien n'a été modifié")
                return plan
            self._pending.pop(peer_id, None)
            result = engine.apply(plan)
            problems = result["errors"]
            for problem in problems[:20]:
                self.log(f"Erreur : {problem}", peer_id)
            elapsed = time.monotonic() - started
            self.log(f"Terminé en {elapsed:.1f} s : {plan.summary()}" + (f" — {len(problems)} erreur(s)" if problems else ""), peer_id)
            self._clear_resume(peer_id)
            self._history_add(peer_id, peer["name"], "synchro", plan, elapsed, problems)
            self._event("on_sync_done", peer=peer["name"], summary=plan.summary(), errors=[str(p)[:200] for p in problems[:5]],
                        seconds=round(elapsed, 1), quick=False)
            if not problems and not plan.warnings:
                self._quick_save(peer_id, remote)
            else:
                self._quick_forget(peer_id)
            self._set(peer_id, state=DONE if not problems else ERROR, percent=100, last_sync=time.time(),
                      summary=plan.summary(), detail="à jour" if not problems else f"{len(problems)} erreur(s) : {problems[0]}")
        except Suspended:
            self.log("Pause prolongée : passe suspendue, autre PC libéré ; elle reprendra à la reprise", peer_id)
            self._save_resume(peer_id, status="interrupted", reason="pause prolongée")
            self._suspended.add(peer_id)
            self._set(peer_id, state=PAUSED, detail=self._paused_detail(peer_id, "en pause"))
        except Cancelled:
            self.log("Synchronisation arrêtée", peer_id)
            self._save_resume(peer_id, status="interrupted", reason="arrêt demandé")
            if self.control.cancelled(token):
                self._set(peer_id, state=STOPPED, detail="synchronisation arrêtée (état conservé, reprise possible)")
            else:
                self._set(peer_id, state=PAUSED, detail=self._paused_detail(peer_id, "arrêtée"))
        except ConfigMismatch as exc:
            self._blocked(peer_id, __import__("sync.configpack", fromlist=["GateResult"]).GateResult(
                False, "peer-diverged", str(exc), ("push", "apply")))
        except (PeerGone, ConnectionError) as exc:
            self.log(f"Pause : {exc} — reprise automatique dès que l'autre PC revient", peer_id)
            self._save_resume(peer_id, status="interrupted", reason=str(exc)[:200])
            self._set(peer_id, state=PAUSED, detail=self._paused_detail(peer_id, f"pair indisponible ({exc})"))
        except RemoteError as exc:
            hint = " (heure des deux PC différente ?)" if "horloge" in str(exc) else ""
            self.log(f"Refusé par l'autre PC : {exc}{hint}", peer_id)
            self._set(peer_id, state=ERROR, detail=f"{exc}{hint}")
        except SyncError as exc:
            self.log(f"Erreur : {exc}", peer_id)
            self._set(peer_id, state=ERROR, detail=str(exc))
        except Exception as exc:  # noqa: BLE001 — jamais de fil mort silencieux : tout est expliqué dans le journal
            self.log(f"Erreur interne {type(exc).__name__}: {exc}", peer_id)
            for line in traceback.format_exc().splitlines()[-12:]:
                self.log("   " + line, peer_id)
            self._set(peer_id, state=ERROR, detail=f"erreur interne ({type(exc).__name__}: {exc}) — voir le journal")
        finally:
            if locked:
                remote.unlock()
            self.control.end_run(token)
            self._own = {"state": IDLE, "percent": 0, "detail": ""}
            self._run.release()
            self._emit(force=True)
        return plan

    def _save_queue(self, peer_id: str, names: list[str]) -> None:
        import json
        with contextlib.suppress(OSError):
            path = self.dir / "state" / f"queue-{peer_id[:16]}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(names), encoding="utf-8")

    def _event(self, name: str, **data) -> None:
        hook = self.event_hook
        if hook:
            with contextlib.suppress(Exception):       # un plugin ne doit jamais casser la synchronisation
                hook(name, data)

    # ── simulation et historique ──────────────────────────────────────────────

    def describe_plan(self, plan: Plan, limit: int = 300) -> list[str]:
        """Une ligne par action prévue (« reçu : projet/fichier ») — pour la simulation et l'historique."""
        labels = {"pull": "reçu", "push": "envoyé", "merge": "fusionné", "del_local": "supprimé ici",
                  "del_remote": "supprimé là-bas"}
        lines = [f"{labels.get(a.kind, a.kind)} : {a.space.split(':', 1)[-1]}/{a.rel}" + (f"  ({a.note})" if a.note else "")
                 for a in plan.actions[:limit]]
        if len(plan.actions) > limit:
            lines.append(f"… et {len(plan.actions) - limit} autre(s)")
        for decision in plan.decisions:
            lines.append(f"à trancher : {decision}")
        return lines

    def _history_path(self) -> Path:
        return self.dir / "state" / "history.json"

    def history(self) -> list[dict]:
        import json
        try:
            return json.loads(self._history_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _history_add(self, peer_id: str, peer_name: str, kind: str, plan: Plan, seconds: float, errors: list) -> None:
        import json
        entries = self.history()
        entries.append({"ts": time.time(), "peer": peer_name, "kind": kind, "summary": plan.summary(),
                        "seconds": round(seconds, 1), "errors": [str(e)[:200] for e in errors[:5]],
                        "details": self.describe_plan(plan, 40)})
        with contextlib.suppress(OSError):
            path = self._history_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(entries[-100:], ensure_ascii=False), encoding="utf-8")

    def clear_history(self) -> None:
        with contextlib.suppress(OSError):
            self._history_path().unlink()

    # ── vérification rapide « déjà à jour » ─────────────────────────────────

    def _quick_path(self, peer_id: str) -> Path:
        return self.dir / "state" / f"quick-{peer_id[:16]}.json"

    def _quick_forget(self, peer_id: str) -> None:
        with contextlib.suppress(OSError):
            self._quick_path(peer_id).unlink()

    def _both_signatures(self, remote) -> tuple[dict, dict]:
        """Empreintes locales et distantes calculées en même temps (aucun contenu lu)."""
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="voktora-sig") as pool:
            far = pool.submit(remote.signatures)
            near = self.store.signatures(self._cancel_flag.is_set)
            return near, far.result()

    def _quick_save(self, peer_id: str, remote) -> None:
        import json
        if not self.settings["quick_check"]:
            return
        try:
            near, far = self._both_signatures(remote)
            full_at = time.time()
            payload = {"settings": self.settings.fingerprint(), "local": near, "remote": far, "full_at": full_at}
            path = self._quick_path(peer_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 — optimisation seulement : jamais bloquant
            self.log(f"Vérification rapide non enregistrée ({type(exc).__name__}: {exc})", peer_id, detail=True)

    def _quick_load(self, peer_id: str) -> dict:
        import json
        try:
            return json.loads(self._quick_path(peer_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _quick_unchanged(self, peer_id: str, remote) -> bool:
        """Vrai si, depuis la dernière synchro réussie, RIEN n'a bougé sur aucun des deux PC (empreinte de noms, tailles
        et dates, sans lire de contenu). Une vérification complète est quand même faite toutes les `full_check_hours` h."""
        if not self.settings["quick_check"]:
            return False
        saved = self._quick_load(peer_id)
        if not saved or saved.get("settings") != self.settings.fingerprint():
            return False
        if time.time() - saved.get("full_at", 0) > float(self.settings["full_check_hours"]) * 3600:
            self.log("Dernière vérification complète ancienne : analyse complète", peer_id, detail=True)
            return False
        self._progress(peer_id, 5, "Vérification rapide : y a-t-il quelque chose à synchroniser ?")
        try:
            near, far = self._both_signatures(remote)
        except (ConnectionError, RemoteError):
            raise
        except Exception as exc:  # noqa: BLE001
            self.log(f"Vérification rapide impossible ({exc}) : analyse complète", peer_id, detail=True)
            return False
        if near == saved.get("local") and far == saved.get("remote"):
            return True
        changed = sorted({k for k in set(near) | set(saved.get("local", {})) if near.get(k) != saved.get("local", {}).get(k)}
                         | {k for k in set(far) | set(saved.get("remote", {})) if far.get(k) != saved.get("remote", {}).get(k)})
        self.log(f"Changements détectés dans {len(changed)} espace(s) : analyse complète", peer_id, detail=True)
        return False

    # ── reprise après interruption ───────────────────────────────────────────

    def _resume_path(self, peer_id: str) -> Path:
        return self.dir / "state" / f"resume-{peer_id[:16]}.json"

    def resume_info(self, peer_id: str) -> dict:
        """Ce qui était en cours quand la synchronisation s'est arrêtée ({} si rien)."""
        import json
        try:
            return json.loads(self._resume_path(peer_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_resume(self, peer_id: str, **fields) -> None:
        import json
        info = {**self.resume_info(peer_id), **fields, "ts": time.time()}
        with contextlib.suppress(OSError):
            path = self._resume_path(peer_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(info), encoding="utf-8")
            tmp.replace(path)

    def _clear_resume(self, peer_id: str) -> None:
        with contextlib.suppress(OSError):
            self._resume_path(peer_id).unlink()

    def _paused_detail(self, peer_id: str, why: str) -> str:
        info = self.resume_info(peer_id)
        pct = int(info.get("done_weight", 0) * 100 / max(1, info.get("total_weight", 1))) if info.get("total_weight") else 0
        where = f" à {pct} %" if pct else ""
        return f"{why} — en pause{where}, reprendra exactement là où elle s'est arrêtée"

    def _space_done(self, peer_id: str, space: str, k: int, n: int) -> None:
        label = "réglages" if space == "cfg" else space[2:] if space.startswith("p:") else space
        self.log(f"Terminé : {label} ({k}/{n})", peer_id)
        self._set(peer_id, changed_at=time.time(), spaces_done=[k, n])

    def resolve(self, peer_id: str, choice: str) -> None:
        """Réponse à « de quelle source synchroniser ? » : 'local' (ce PC), 'remote' (l'autre), 'primary'."""
        if choice not in ("local", "remote", "primary"):
            self._pending.pop(peer_id, None)
            self._set(peer_id, state=ONLINE, detail="synchronisation annulée")
            return
        self._pending.pop(peer_id, None)
        self._save_resume(peer_id, choice=choice)           # le choix survit à une coupure : on ne le redemande pas
        threading.Thread(target=self.sync_peer, args=(peer_id, choice), daemon=True, name="voktora-sync-run").start()

    def _progress(self, peer_id: str, percent: int, detail: str) -> None:
        self._own = {"state": SYNCING, "percent": percent, "detail": detail}
        self._set(peer_id, state=SYNCING, percent=percent, detail=detail)

    # ── appairage ────────────────────────────────────────────────────────────

    def preferred_address(self) -> str:
        addrs = net.local_addresses()
        return (addrs["tailscale"] or addrs["lan"] or ["127.0.0.1"])[0]

    def create_invite(self, host: str | None = None) -> str:
        """Code d'appairage à saisir sur l'autre PC (valable 10 min, usage unique)."""
        import base64
        secret = secure.new_secret()
        s = self.settings
        s["invites"] = [i for i in s["invites"] if i.get("expires", 0) > time.time()][-4:] + [
            {"secret": base64.urlsafe_b64encode(secret).decode(), "expires": time.time() + INVITE_TTL}]
        s.save()
        return secure.make_pairing_code(s.device_id, s["device_name"], host or self.preferred_address(),
                                        s["port"], secret, s["primary_id"])

    def join(self, code: str) -> dict:
        """Utilise un code reçu de l'autre PC. Lève ValueError (code), ConnectionError ou RemoteError."""
        data = secure.parse_pairing_code(code)
        if data["id"] == self.settings.device_id:
            raise ValueError("Ce code vient de ce PC : saisissez-le sur l'autre.")
        s = self.settings
        reply = pair(data, s.device_id, s["device_name"], s["port"])
        s.add_peer(data["id"], reply.get("name") or data["name"], data["host"], data["port"], data["secret"])
        if data["primary"]:
            s.set_primary(data["primary"])
        s["enabled"] = True
        s.save()
        self.restart()
        return reply

    def forget(self, peer_id: str) -> None:
        self.settings.remove_peer(peer_id)
        self.settings.save()
        self.status.pop(peer_id, None)
        self._emit()

    # ── configuration et rôles : API publique (la fenêtre n'appelle que celle-ci) ──

    def push_config(self, peer_id: str | None = None):
        return self.cfg.push(peer_id) if peer_id else self.cfg.push_all()

    def config_preview(self, peer_id: str):
        return self.cfg.preview(peer_id)

    def apply_received_config(self, peer_id: str, **options):
        return self.cfg.apply(peer_id, **options)

    def fetch_group_config(self, peer_id: str):
        return self.cfg.fetch_from(peer_id)

    def set_group_mode(self, mode: str, leader_id: str = "", takeover: bool = False):
        return self.groups.propose(mode, leader_id, takeover)

    def abdicate(self, successor: str = ""):
        return self.groups.abdicate(successor)

    def set_primary(self, device_id: str) -> None:
        self.settings.set_primary(device_id)
        self.settings.save()
        self._emit()
