"""
Voktora — p2p.store
Données persistantes du module P2P : réglages, contacts, projets partagés, historique de discussion.
Tout est écrit de façon atomique avec des droits 0600 dans `<données>/p2p/` (jamais synchronisé).
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import ClassVar

from .identity import IdentityError, decode_identity, encode_identity

STRATEGIES = ("ask", "mine", "theirs", "newest", "keep_both", "merge", "skip")
STRATEGY_LABELS = {
    "ask": "Demander pour chaque conflit",
    "mine": "Garder ma version",
    "theirs": "Prendre leur version",
    "newest": "La plus récente gagne",
    "keep_both": "Garder les deux (leur version est ajoutée à côté)",
    "merge": "Fusionner les textes, sinon garder les deux",
    "skip": "Ne pas toucher aux fichiers en conflit",
}
MODES = ("manual", "auto")
DEFAULT_PORT = 47830
CHAT_KEEP = 3000
CHAT_MAX = 5000


def p2p_dir(base: Path | None = None) -> Path:
    if base is None:
        import core
        base = core.get_data_dir()
    folder = base / "p2p"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


@dataclass
class Contact:
    pub: str                       # clé publique, hexadécimal
    label: str                     # nom choisi par l'utilisateur local
    address: str = ""              # « hôte:port » où joindre ce contact (peut rester vide s'il nous appelle)
    verified: bool = False         # nombre de sécurité comparé avec la personne
    added: float = field(default_factory=time.time)
    last_seen: float = 0.0
    remote_name: str = ""          # nom que le contact se donne (reçu dans la poignée de main authentifiée)

    @property
    def public(self) -> bytes:
        return bytes.fromhex(self.pub)

    @property
    def identity_string(self) -> str:
        return encode_identity(self.public)


@dataclass
class Share:
    id: str
    contact: str                   # clé publique (hex) du contact
    path: str                      # dossier local du projet
    name: str
    mode: str = "manual"           # manual | auto
    strategy: str = "ask"
    created: float = field(default_factory=time.time)
    last_sync: float = 0.0
    status: str = "new"            # new | synced | incomplete | rolled_back | error
    detail: str = ""


def parse_address(text: str) -> tuple[str, int]:
    """« hôte:port » → (hôte, port) ; lève ValueError si l'adresse est invalide."""
    text = text.strip()
    if not text:
        raise ValueError("adresse vide")
    host, sep, port = text.rpartition(":")
    if not sep or not host:
        raise ValueError("format attendu : hôte:port")
    host = host.strip("[]")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError("port invalide")
    if not host or any(c.isspace() for c in host):
        raise ValueError("hôte invalide")
    return host, int(port)


class P2PStore:
    def __init__(self, base: Path | None = None):
        self.dir = p2p_dir(base)
        self._lock = threading.RLock()

    # ── réglages ─────────────────────────────────────────────────────────────

    DEFAULTS: ClassVar[dict] = {"enabled": False, "port": DEFAULT_PORT, "name": "", "allow_public": False}

    def settings(self) -> dict:
        with self._lock:
            data = _read_json(self.dir / "settings.json", {})
        merged = {**self.DEFAULTS, **{k: v for k, v in data.items() if k in self.DEFAULTS}}
        if not (isinstance(merged["port"], int) and 1 <= merged["port"] <= 65535):
            merged["port"] = DEFAULT_PORT
        return merged

    def set_settings(self, **values) -> dict:
        with self._lock:
            current = self.settings()
            current.update({k: v for k, v in values.items() if k in self.DEFAULTS})
            _write_private(self.dir / "settings.json", json.dumps(current))
        return current

    # ── contacts ─────────────────────────────────────────────────────────────

    def _contacts_raw(self) -> dict[str, dict]:
        return _read_json(self.dir / "contacts.json", {})

    def contacts(self) -> list[Contact]:
        out = []
        for pub, doc in self._contacts_raw().items():
            with contextlib.suppress(TypeError, ValueError):
                out.append(Contact(**{**doc, "pub": pub}))
        return sorted(out, key=lambda c: c.label.lower())

    def contact(self, pub: bytes | str) -> Contact | None:
        key = pub.hex() if isinstance(pub, bytes) else pub
        return next((c for c in self.contacts() if c.pub == key), None)

    def add_contact(self, identity_text: str, label: str, address: str = "", own_public: bytes | None = None) -> Contact:
        public = decode_identity(identity_text)                      # lève IdentityError
        if own_public is not None and public == own_public:
            raise IdentityError("C'est votre propre identité.")
        label = label.strip()[:64]
        if not label:
            raise ValueError("Donnez un nom à ce contact.")
        if address.strip():
            parse_address(address)
        with self._lock:
            raw = self._contacts_raw()
            if public.hex() in raw:
                raise ValueError("Ce contact existe déjà.")
            contact = Contact(pub=public.hex(), label=label, address=address.strip())
            raw[contact.pub] = {k: v for k, v in asdict(contact).items() if k != "pub"}
            _write_private(self.dir / "contacts.json", json.dumps(raw, indent=1))
        return contact

    def update_contact(self, pub: str, **values) -> None:
        allowed = {"label", "address", "verified", "last_seen", "remote_name"}
        with self._lock:
            raw = self._contacts_raw()
            if pub not in raw:
                return
            for key, value in values.items():
                if key not in allowed:
                    continue
                if key == "address" and value:
                    parse_address(value)
                raw[pub][key] = value
            _write_private(self.dir / "contacts.json", json.dumps(raw, indent=1))

    def remove_contact(self, pub: str) -> None:
        with self._lock:
            raw = self._contacts_raw()
            raw.pop(pub, None)
            _write_private(self.dir / "contacts.json", json.dumps(raw, indent=1))
            shares = self._shares_raw()
            _write_private(self.dir / "shares.json", json.dumps({k: v for k, v in shares.items() if v.get("contact") != pub}, indent=1))

    # ── projets partagés ─────────────────────────────────────────────────────

    def _shares_raw(self) -> dict[str, dict]:
        return _read_json(self.dir / "shares.json", {})

    def shares(self, contact: str | None = None) -> list[Share]:
        out = []
        for sid, doc in self._shares_raw().items():
            with contextlib.suppress(TypeError, ValueError):
                share = Share(**{**doc, "id": sid})
                if contact is None or share.contact == contact:
                    out.append(share)
        return sorted(out, key=lambda s: s.name.lower())

    def share(self, share_id: str) -> Share | None:
        return next((s for s in self.shares() if s.id == share_id), None)

    def add_share(self, contact: str, path: str, name: str, share_id: str | None = None, mode: str = "manual",
                  strategy: str = "ask") -> Share:
        if mode not in MODES or strategy not in STRATEGIES:
            raise ValueError("mode ou stratégie inconnu")
        share = Share(id=share_id or secrets.token_hex(8), contact=contact, path=str(path), name=name[:80],
                      mode=mode, strategy=strategy)
        with self._lock:
            raw = self._shares_raw()
            if share.id in raw:
                raise ValueError("Ce partage existe déjà.")
            raw[share.id] = {k: v for k, v in asdict(share).items() if k != "id"}
            _write_private(self.dir / "shares.json", json.dumps(raw, indent=1))
        return share

    def update_share(self, share_id: str, **values) -> None:
        allowed = {"path", "name", "mode", "strategy", "last_sync", "status", "detail"}
        with self._lock:
            raw = self._shares_raw()
            if share_id not in raw:
                return
            for key, value in values.items():
                if key not in allowed:
                    continue
                if (key == "mode" and value not in MODES) or (key == "strategy" and value not in STRATEGIES):
                    raise ValueError("valeur inconnue")
                raw[share_id][key] = value
            _write_private(self.dir / "shares.json", json.dumps(raw, indent=1))

    def remove_share(self, share_id: str) -> None:
        with self._lock:
            raw = self._shares_raw()
            raw.pop(share_id, None)
            _write_private(self.dir / "shares.json", json.dumps(raw, indent=1))

    def share_state_dir(self, share_id: str) -> Path:
        if not share_id.isalnum():
            raise ValueError("identifiant de partage invalide")
        folder = self.dir / "shares" / share_id
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder

    # ── discussion ───────────────────────────────────────────────────────────

    def _chat_path(self, pub: str) -> Path:
        if not all(c in "0123456789abcdef" for c in pub) or len(pub) != 64:
            raise ValueError("clé invalide")
        return self.dir / "chat" / f"{pub}.jsonl"

    def append_chat(self, pub: str, outgoing: bool, text: str, ts: float | None = None, msg_id: str = "") -> dict:
        entry = {"id": msg_id or secrets.token_hex(6), "out": outgoing, "text": text[:8000], "ts": ts or time.time()}
        path = self._chat_path(pub)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._trim_chat(path)
        return entry

    @staticmethod
    def _trim_chat(path: Path) -> None:
        try:
            if path.stat().st_size < 400_000:
                return
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        if len(lines) > CHAT_MAX:
            _write_private(path, "\n".join(lines[-CHAT_KEEP:]) + "\n")

    def chat(self, pub: str, limit: int = 200) -> list[dict]:
        try:
            lines = self._chat_path(pub).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-limit:]:
            with contextlib.suppress(ValueError):
                entry = json.loads(line)
                if isinstance(entry, dict) and "text" in entry:
                    out.append(entry)
        return out

    def clear_chat(self, pub: str) -> None:
        with contextlib.suppress(OSError):
            self._chat_path(pub).unlink()
