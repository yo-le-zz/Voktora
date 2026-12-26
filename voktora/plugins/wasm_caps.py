"""
Voktora — plugins.wasm_caps
Capacités MÉDIATISÉES offertes à un plugin WebAssembly : réseau, fichiers du projet, demandes de permission, quotas.

Le module n'a aucun accès direct : il demande, l'hôte vérifie (liste d'hôtes, motifs de chemins, mode, quotas, accord de
l'utilisateur) puis exécute lui-même. Appels disponibles via `host_call` :
  net.fetch({url, method, headers, body|body_b64, timeout})   fs.read / fs.write / fs.list / fs.stat / fs.remove
  permissions.request("network"|"files")                       permissions.list()
"""

from __future__ import annotations

import base64
import contextlib
import fnmatch
import http.client
import ipaddress
import json
import os
import socket
import ssl
import stat
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .sandbox_schema import OPTIONAL_KEYS, QUOTA_DEFAULTS

MAX_BODY = 1024 * 1024
MAX_READ = 8 * 1024 * 1024
MAX_LIST = 5000
MAX_REDIRECTS = 3
HOP_BY_HOP = {"host", "connection", "content-length", "transfer-encoding", "upgrade", "proxy-authorization", "te", "trailer"}
NAMES = ("net.fetch", "fs.read", "fs.write", "fs.list", "fs.stat", "fs.remove", "permissions.request", "permissions.list")

Ask = Callable[[str, str], bool]


class CapabilityError(Exception):
    """Refus d'une capacité (non accordée, hors liste, quota, refus de l'utilisateur) : renvoyé au module comme erreur."""


class Meter:
    """Cadence d'appels (seau de jetons) et compteurs cumulés de la session."""

    def __init__(self, quotas: dict | None = None):
        self.q = {**QUOTA_DEFAULTS, **(quotas or {})}
        self.calls = self.net_requests = self.net_bytes = self.write_bytes = 0
        self._tokens, self._stamp = float(self.q["calls_per_second"]), time.monotonic()
        self._lock = threading.Lock()

    def tick(self) -> None:
        with self._lock:
            now = time.monotonic()
            rate = self.q["calls_per_second"]
            self._tokens = min(float(rate), self._tokens + (now - self._stamp) * rate)
            self._stamp = now
            if self._tokens < 1:
                raise CapabilityError("Quota dépassé : trop d'appels par seconde.")
            self._tokens -= 1
            self.calls += 1

    def charge(self, field: str, amount: int, limit_key: str) -> None:
        with self._lock:
            if getattr(self, field) + amount > self.q[limit_key]:
                raise CapabilityError(f"Quota dépassé : {limit_key}.")
            setattr(self, field, getattr(self, field) + amount)

    def snapshot(self) -> dict:
        return {"calls": self.calls, "net_requests": self.net_requests, "net_bytes": self.net_bytes,
                "write_bytes": self.write_bytes}


# ── réseau ───────────────────────────────────────────────────────────────────────────────────────────────────────

def host_matches(pattern: str, host: str, port: int) -> bool:
    name, _, wanted_port = pattern.partition(":")
    if wanted_port and int(wanted_port) != port:
        return False
    if name.startswith("*."):
        return host.endswith(name[1:]) and len(host) > len(name) - 1               # « *.x » : sous-domaines seulement
    return host == name


def _connect(ips: list[str], port: int, timeout: float) -> socket.socket:
    """Première adresse VALIDÉE qui répond (IPv6 puis IPv4, par exemple) ; aucune nouvelle résolution."""
    error: OSError = OSError("aucune adresse")
    for ip in ips[:4]:
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError as exc:
            error = exc
    raise error


class _Pinned:
    """Connexion HTTP(S) vers une adresse DÉJÀ validée : un second DNS ne peut pas rediriger vers une adresse interne."""

    @staticmethod
    def make(scheme: str, host: str, port: int, ips: list[str], timeout: float):
        if scheme == "https":
            context = ssl.create_default_context()

            class Secure(http.client.HTTPSConnection):
                def connect(self):
                    sock = _connect(ips, port, timeout)
                    self.sock = context.wrap_socket(sock, server_hostname=host)

            return Secure(host, port, timeout=timeout, context=context)

        class Plain(http.client.HTTPConnection):
            def connect(self):
                self.sock = _connect(ips, port, timeout)

        return Plain(host, port, timeout=timeout)


def _resolve(host: str, port: int, allow_private: bool) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise CapabilityError(f"Hôte introuvable : {host}") from exc
    addresses = [i[4][0] for i in infos]
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if (not ip.is_global or ip.is_multicast) and not allow_private:
            raise CapabilityError(f"Adresse non publique refusée ({address}) : réglage « allow_private » requis.")
    if not addresses:
        raise CapabilityError(f"Hôte introuvable : {host}")
    return list(dict.fromkeys(addresses))                  # toutes validées ci-dessus


class Broker:
    def __init__(self, plugin_id: str, sandbox: dict, project_root: Callable[[], Path | None] | None = None,
                 ask: Ask | None = None, grants_file: Path | None = None, meter: Meter | None = None,
                 stopped: threading.Event | None = None):
        self.plugin_id, self.sandbox = plugin_id, sandbox
        self.project_root = project_root or (lambda: None)
        self.ask = ask or (lambda kind, text: False)
        self.meter = meter or Meter(sandbox.get("quotas"))
        self._grants_file = grants_file                       # HORS de tout dossier visible du module
        self._stopped = stopped or threading.Event()
        self._granted = self._load_grants()

    # ── accords mémorisés ────────────────────────────────────────────────────
    def _load_grants(self) -> dict[str, bool]:
        if self._grants_file is None:
            return {}
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(self._grants_file.read_text(encoding="utf-8"))
            return {k: v for k, v in data.items() if k in OPTIONAL_KEYS and isinstance(v, bool)}
        return {}

    def _save_grants(self) -> None:
        if self._grants_file is not None:
            self._grants_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._grants_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._granted), encoding="utf-8")
            os.replace(tmp, self._grants_file)

    def forget_grants(self) -> None:
        self._granted = {}
        self._save_grants()

    def _network(self) -> dict | None:
        if "network" in self.sandbox:
            return self.sandbox["network"]
        return self.sandbox.get("optional", {}).get("network") if self._granted.get("network") else None

    def _files(self) -> list[dict]:
        if "files" in self.sandbox:
            return self.sandbox["files"]
        return self.sandbox.get("optional", {}).get("files", []) if self._granted.get("files") else []

    # ── point d'entrée ───────────────────────────────────────────────────────
    def dispatch(self, name: str, args: list) -> Any:
        self.meter.tick()
        if name not in NAMES:
            raise CapabilityError(f"Capacité inconnue : {name}")
        try:
            return getattr(self, "_" + name.replace(".", "_"))(*args)
        except CapabilityError:
            raise
        except (TypeError, ValueError, KeyError, AttributeError, OSError) as exc:   # arguments fournis par le module
            raise CapabilityError(f"Appel « {name} » invalide : {exc}") from exc

    def _permissions_list(self) -> dict:
        optional = self.sandbox.get("optional", {})
        return {"granted": sorted(k for k, v in self._granted.items() if v and k in optional),
                "available": sorted(optional), "denied": sorted(k for k, v in self._granted.items() if not v)}

    def _permissions_request(self, capability: str) -> bool:
        optional = self.sandbox.get("optional", {})
        if capability not in optional:
            raise CapabilityError(f"Permission inconnue ou non déclarée dans le manifeste : {capability}")
        if capability in self._granted:
            return self._granted[capability]                          # accord ou refus déjà mémorisé
        from .sandbox_schema import describe
        text = next((line for line in describe({capability: optional[capability]}) if line.startswith(("🌐", "📁"))), capability)
        answer = bool(self.ask("permission", f"Le plugin « {self.plugin_id} » demande : {text}"))
        self._granted[capability] = answer
        self._save_grants()
        return answer

    # ── réseau ───────────────────────────────────────────────────────────────
    def _net_fetch(self, request: dict) -> dict:
        policy = self._network()
        if policy is None:
            raise CapabilityError("Accès réseau non accordé à ce plugin.")
        if not isinstance(request, dict):
            raise CapabilityError("Requête invalide.")
        method = str(request.get("method", "GET")).upper()
        if method not in policy["methods"]:
            raise CapabilityError(f"Méthode {method} non autorisée.")
        body = base64.b64decode(request["body_b64"]) if request.get("body_b64") else str(request.get("body", "")).encode()
        if len(body) > MAX_BODY:
            raise CapabilityError("Corps de requête trop grand.")
        headers = {str(k): str(v) for k, v in (request.get("headers") or {}).items() if str(k).lower() not in HOP_BY_HOP}
        timeout = min(max(float(request.get("timeout", 10)), 1.0), 60.0)
        url = str(request.get("url", ""))
        deadline, origin = time.monotonic() + timeout, None          # délai TOTAL, redirections comprises
        for _hop in range(MAX_REDIRECTS + 1):
            parts = urllib.parse.urlsplit(url)
            scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
            if scheme not in ("http", "https") or not host or parts.username or parts.password:
                raise CapabilityError("URL refusée (schéma, hôte ou identifiants).")
            if scheme == "http" and policy["https_only"]:
                raise CapabilityError("HTTP non chiffré refusé (https_only).")
            port = parts.port or (443 if scheme == "https" else 80)
            if not any(host_matches(p, host, port) for p in policy["hosts"]):
                raise CapabilityError(f"Hôte non autorisé : {host}:{port}")
            if origin is not None and origin != (scheme, host, port):   # secrets jamais transmis à une autre origine
                headers = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "cookie")}
            origin = (scheme, host, port)
            ips = _resolve(host, port, policy["allow_private"])
            self.meter.charge("net_requests", 1, "net_requests")
            self.meter.charge("net_bytes", len(body), "net_bytes")
            conn = _Pinned.make(scheme, host, port, ips, timeout)
            try:
                target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                conn.request(method, target, body=body or None, headers=headers)
                response = conn.getresponse()
                if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                    url = urllib.parse.urljoin(url, response.getheader("Location"))
                    if response.status == 303 or (response.status in (301, 302) and method == "POST"):
                        method, body = "GET", b""
                    response.read(0)
                    continue                                             # chaque saut est revalidé (hôte, adresse)
                limit = self.meter.q["response_bytes"]
                chunks, size = [], 0
                while size <= limit:
                    if self._stopped.is_set() or time.monotonic() > deadline:
                        raise CapabilityError("Échec réseau : délai total dépassé ou plugin arrêté.")
                    chunk = response.read1(min(65536, limit + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                data = b"".join(chunks)
                truncated = len(data) > limit
                data = data[:limit]
                self.meter.charge("net_bytes", len(data), "net_bytes")
                return {"status": response.status, "headers": {k.lower(): v for k, v in response.getheaders()},
                        "body_b64": base64.b64encode(data).decode(), "truncated": truncated, "url": url}
            except (OSError, http.client.HTTPException) as exc:
                raise CapabilityError(f"Échec réseau : {exc}") from exc
            finally:
                conn.close()
        raise CapabilityError("Trop de redirections.")

    # ── fichiers du projet ───────────────────────────────────────────────────
    def _locate(self, rel: Any, mode: str) -> tuple[Path, dict]:
        from sync.store import SyncPathError, clean_rel, is_git_sensitive
        root = self.project_root()
        if root is None:
            raise CapabilityError("Aucun projet n'est ouvert.")
        try:
            cleaned = clean_rel(str(rel))
        except SyncPathError as exc:
            raise CapabilityError(f"Chemin refusé : {rel}") from exc
        base = Path(os.path.realpath(root))
        target = Path(os.path.realpath(base / cleaned))
        if base not in target.parents:
            raise CapabilityError("Le chemin sort du projet (lien symbolique).")
        real = target.relative_to(base).as_posix()
        if any(is_git_sensitive(p) or ".git" in p.lower().split("/") for p in (cleaned, real)):
            raise CapabilityError("Le dossier .git est inaccessible aux plugins.")
        for grant in self._files():
            if ((mode == "read" or grant["mode"] == "write")
                    and all(any(fnmatch.fnmatchcase(p, pat) for pat in grant["paths"]) for p in (cleaned, real))):
                return target, grant
        raise CapabilityError(f"Accès {'en écriture ' if mode == 'write' else ''}non accordé pour : {cleaned}")

    def _fs_read(self, rel: str) -> dict:
        target, _ = self._locate(rel, "read")
        try:
            if target.stat().st_size > MAX_READ:
                raise CapabilityError("Fichier trop gros (8 Mio maximum).")
            data = target.read_bytes()
        except OSError as exc:
            raise CapabilityError(f"Lecture impossible : {exc.strerror or exc}") from exc
        return {"data_b64": base64.b64encode(data).decode(), "size": len(data)}

    def _fs_stat(self, rel: str) -> dict:
        target, _ = self._locate(rel, "read")
        try:
            st = target.stat()
        except OSError:
            return {"exists": False}
        return {"exists": True, "is_dir": target.is_dir(), "size": st.st_size, "mtime_ns": st.st_mtime_ns}

    def _fs_list(self, rel: str = "") -> dict:
        root = self.project_root()
        if root is None:
            raise CapabilityError("Aucun projet n'est ouvert.")
        base = Path(os.path.realpath(root))
        folder = Path(os.path.realpath(base / str(rel)))
        if base != folder and base not in folder.parents:
            raise CapabilityError("Le chemin sort du projet.")
        out = []
        try:
            for entry in sorted(folder.iterdir())[:MAX_LIST]:
                child = f"{Path(os.path.relpath(entry, base)).as_posix()}"
                with contextlib.suppress(CapabilityError):
                    self._locate(child, "read")                              # seuls les fichiers lisibles sont listés
                    out.append({"name": entry.name, "path": child, "is_dir": entry.is_dir(),
                                "size": entry.stat().st_size if entry.is_file() else 0})
        except OSError as exc:
            raise CapabilityError(f"Liste impossible : {exc.strerror or exc}") from exc
        return {"entries": out}

    def _confirm_write(self, grant: dict, rel: str, what: str) -> None:
        if grant.get("confirm", True) and not self.ask("write", f"Le plugin « {self.plugin_id} » veut {what} « {rel} »."):
            raise CapabilityError("Écriture refusée par l'utilisateur.")

    def _fs_write(self, rel: str, content: dict | str) -> dict:
        target, grant = self._locate(rel, "write")
        data = (base64.b64decode(content["data_b64"]) if isinstance(content, dict) and "data_b64" in content
                else str(content["text"] if isinstance(content, dict) else content).encode("utf-8"))
        if len(data) > MAX_READ:
            raise CapabilityError("Contenu trop gros (8 Mio maximum).")
        self._confirm_write(grant, str(rel), "écrire dans")
        self.meter.charge("write_bytes", len(data), "write_bytes")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".voktora-plugin-")   # nom imprévisible, O_EXCL
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.chmod(tmp, mode)
                os.replace(tmp, target)                                       # jamais de fichier à moitié écrit
            finally:
                Path(tmp).unlink(missing_ok=True)
        except OSError as exc:
            raise CapabilityError(f"Écriture impossible : {exc.strerror or exc}") from exc
        return {"written": len(data)}

    def _fs_remove(self, rel: str) -> dict:
        target, grant = self._locate(rel, "write")
        grant = {**grant, "confirm": True}                                    # supprimer demande toujours confirmation
        self._confirm_write(grant, str(rel), "supprimer")
        try:
            target.unlink()
        except OSError as exc:
            raise CapabilityError(f"Suppression impossible : {exc.strerror or exc}") from exc
        return {"removed": True}
