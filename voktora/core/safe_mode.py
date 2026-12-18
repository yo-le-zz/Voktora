"""
Voktora — core.safe_mode
Mode sécurisé : démarrage sans plugins, sans GPU et sans image de démarrage.

Il s'active tout seul quand les deux derniers lancements ne se sont pas terminés proprement (plantage, arrêt brutal),
ou à la demande : `--safe-mode` ou `VOKTORA_SAFE_MODE=1`. Un lancement qui se termine normalement le désactive.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

UNCLEAN_LIMIT = 2

_data_dir: Path | None = None
_active = False
_reason = ""


def _paths(data_dir: Path) -> tuple[Path, Path]:
    return data_dir / "cache" / "running.marker", data_dir / "cache" / "launch-state.json"


def begin(data_dir: Path, argv: list[str] | None = None, env: dict[str, str] | None = None) -> bool:
    """À appeler une fois au démarrage. Renvoie True si le mode sécurisé est actif."""
    global _data_dir, _active, _reason
    argv = list(os.sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    marker, state_file = _paths(data_dir)
    unclean = 0
    with contextlib.suppress(OSError, ValueError, TypeError):
        unclean = int(json.loads(state_file.read_text(encoding="utf-8")).get("unclean", 0))
    unclean = unclean + 1 if marker.exists() else 0           # le témoin n'a pas été retiré : arrêt non propre
    with contextlib.suppress(OSError):
        marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        state_file.write_text(json.dumps({"unclean": unclean}), encoding="utf-8")
        marker.write_text(str(os.getpid()), encoding="utf-8")
    _data_dir = data_dir
    if "--safe-mode" in argv or env.get("VOKTORA_SAFE_MODE") == "1":
        _active, _reason = True, "demandé"
    elif unclean >= UNCLEAN_LIMIT:
        _active, _reason = True, f"{unclean} arrêts anormaux consécutifs"
    else:
        _active, _reason = False, ""
    return _active


def mark_clean() -> None:
    """Arrêt contrôlé de l'application : retire le témoin (appelé par core.shutdown)."""
    if _data_dir is None:
        return
    marker, state_file = _paths(_data_dir)
    with contextlib.suppress(OSError):
        marker.unlink()
        state_file.write_text(json.dumps({"unclean": 0}), encoding="utf-8")


def active() -> bool:
    return _active


def reason() -> str:
    return _reason


def reset() -> None:                                           # tests
    global _data_dir, _active, _reason
    _data_dir, _active, _reason = None, False, ""
