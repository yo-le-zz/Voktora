"""
Voktora — core.startup_cache
Image de la dernière fenêtre, affichée dès le lancement pendant que la vraie se construit.

Stockée dans le dossier de données (lisible par l'utilisateur seul) : elle montre les noms des projets.
`VOKTORA_NO_SNAPSHOT=1` la désactive et l'efface.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024


def snapshot_path(data_dir: Path) -> Path:
    return data_dir / "cache" / "last-window.png"


def load(data_dir: Path) -> Path | None:
    path = snapshot_path(data_dir)
    if os.environ.get("VOKTORA_NO_SNAPSHOT") == "1":
        with contextlib.suppress(OSError):
            path.unlink()
        return None
    try:
        return path if 0 < path.stat().st_size <= MAX_BYTES else None
    except OSError:
        return None


def save(data_dir: Path, pixmap) -> None:
    """Écriture atomique ; un échec ne doit jamais gêner la fermeture."""
    if os.environ.get("VOKTORA_NO_SNAPSHOT") == "1":
        return
    path = snapshot_path(data_dir)
    temporary = path.with_suffix(".tmp.png")
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT, 0o600))
        # qualité 80 = compression légère : l'écriture reste rapide à la fermeture
        if pixmap.save(str(temporary), "PNG", 80):
            os.replace(temporary, path)


def read_state(data_dir: Path) -> dict:
    """Petites valeurs affichables avant tout calcul (taille de fenêtre, compteurs de santé)."""
    try:
        state = json.loads((data_dir / "cache" / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def write_state(data_dir: Path, **values) -> None:
    path = data_dir / "cache" / "state.json"
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({**read_state(data_dir), **values}), encoding="utf-8")
        os.replace(temporary, path)


def valid_counts(value) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(type(v) is int and v >= 0 for v in value)
