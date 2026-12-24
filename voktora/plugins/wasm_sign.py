"""
Voktora — plugins.wasm_sign
Signature Ed25519 d'un plugin WebAssembly : couvre l'identifiant, la version et l'empreinte de CHAQUE fichier.
Vérifiée avant chaque chargement ; obligatoire si le réglage `plugins.require_signed_wasm` est actif.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import signing

SIG_NAME = "plugin.sig"
_IGNORED = {SIG_NAME, ".voktora-lock.json"}


def payload(folder: Path, plugin_id: str, version: str) -> bytes:
    from .lock import LOCK_NAME
    files = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(folder.rglob("*"))
             if p.is_file() and p.name not in _IGNORED | {LOCK_NAME} and ".git" not in p.relative_to(folder).parts}
    return json.dumps({"id": plugin_id, "version": version, "files": files}, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sign(folder: Path, plugin_id: str, version: str, private_hex: str) -> Path:
    target = folder / SIG_NAME
    target.write_text(signing.sign(payload(folder, plugin_id, version), private_hex) + "\n", encoding="utf-8")
    return target


def check(folder: Path, plugin_id: str, version: str, keys: list[str], required: bool) -> str:
    """Clé signataire, ou "" si non signé et non exigé. Lève SignatureError sinon."""
    path = folder / SIG_NAME
    if not path.is_file():
        if required:
            raise signing.SignatureError("plugin non signé, alors que la signature est obligatoire")
        return ""
    if not keys:
        if required:
            raise signing.SignatureError("aucune clé de confiance configurée pour vérifier la signature")
        return ""
    return signing.verify(payload(folder, plugin_id, version), path.read_bytes(), keys)
