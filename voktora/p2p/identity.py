"""
Voktora — p2p.identity
Identité cryptographique d'un utilisateur : une paire de clés Ed25519 (signature).

Deux utilisateurs s'échangent leur **chaîne d'identité** (clé publique + somme de contrôle, à copier par n'importe quel
canal) puis comparent de vive voix ou par un autre canal leur **nombre de sécurité** : si les deux nombres sont
identiques, personne ne s'est glissé au milieu de l'échange.

La clé privée est conservée dans `p2p/identity.json` (droits 0600, écriture atomique) ; elle ne quitte jamais l'appareil.
"""

from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIX = "voktora-id1:"


class IdentityError(ValueError):
    """Chaîne d'identité invalide (faute de frappe, tronquée, autre version)."""


def encode_identity(public: bytes) -> str:
    """Chaîne à partager : préfixe + clé publique + 4 octets de somme de contrôle, en base32 minuscule."""
    body = public + hashlib.sha256(b"voktora-id1" + public).digest()[:4]
    return PREFIX + base64.b32encode(body).decode("ascii").rstrip("=").lower()


def decode_identity(text: str) -> bytes:
    """Clé publique (32 octets) d'une chaîne d'identité ; tolère espaces et retours à la ligne ajoutés en route."""
    cleaned = "".join(text.split()).lower()
    if not cleaned.startswith(PREFIX):
        raise IdentityError("Ce n'est pas une identité Voktora (elle doit commencer par « voktora-id1: »).")
    payload = cleaned[len(PREFIX):].upper()
    try:
        body = base64.b32decode(payload + "=" * (-len(payload) % 8))
    except ValueError as exc:
        raise IdentityError("Identité illisible : caractères invalides.") from exc
    if len(body) != 36:
        raise IdentityError("Identité tronquée ou trop longue.")
    public, check = body[:32], body[32:]
    if hashlib.sha256(b"voktora-id1" + public).digest()[:4] != check:
        raise IdentityError("Somme de contrôle incorrecte : une faute de frappe s'est glissée dans l'identité.")
    return public


def safety_number(mine: bytes, theirs: bytes) -> str:
    """Nombre de sécurité (30 chiffres) identique des deux côtés : à comparer hors de la connexion."""
    low, high = sorted((mine, theirs))
    digest = hashlib.sha256(b"voktora-safety-1" + low + high).digest()
    groups = [int.from_bytes(digest[i * 4:(i + 1) * 4], "big") % 100000 for i in range(6)]
    return " ".join(f"{g:05d}" for g in groups)


def verify(public: bytes, signature: bytes, message: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
    except (InvalidSignature, ValueError):
        return False
    return True


class Identity:
    """Identité locale : clé de signature + nom affiché aux contacts."""

    def __init__(self, key: Ed25519PrivateKey, name: str):
        self._key = key
        self.name = name

    @classmethod
    def generate(cls, name: str = "") -> Identity:
        return cls(Ed25519PrivateKey.generate(), name or _default_name())

    @property
    def public(self) -> bytes:
        return self._key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    @property
    def string(self) -> str:
        return encode_identity(self.public)

    def sign(self, message: bytes) -> bytes:
        return self._key.sign(message)

    # ── stockage ─────────────────────────────────────────────────────────────

    @classmethod
    def load_or_create(cls, path: Path, name: str = "") -> Identity:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            seed = base64.b64decode(data["seed"], validate=True)
            identity = cls(Ed25519PrivateKey.from_private_bytes(seed), str(data.get("name") or _default_name()))
            if name and name != identity.name:
                identity.name = name
                identity.save(path)
            return identity
        except (OSError, ValueError, KeyError, TypeError):
            identity = cls.generate(name)
            identity.save(path)
            return identity

    def save(self, path: Path) -> None:
        seed = self._key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                       serialization.NoEncryption())
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"seed": base64.b64encode(seed).decode("ascii"), "name": self.name}, handle)
        os.replace(tmp, path)
        with contextlib.suppress(OSError):
            path.chmod(0o600)


def _default_name() -> str:
    with contextlib.suppress(Exception):
        return getpass.getuser()
    return "voktora"
