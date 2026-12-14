"""
Voktora — core.gpu
Présentation des fenêtres par le GPU (QRhi de Qt : OpenGL, Direct3D ou Metal selon le système).

Qt Widgets continue de dessiner avec QPainter : le GPU prend en charge la composition et l'affichage.
`VOKTORA_GPU=0` désactive, `VOKTORA_GPU=1` force. Si le démarrage précédent s'est interrompu pendant
l'initialisation graphique (pilote défaillant), le GPU reste désactivé jusqu'à la version suivante.
"""

from __future__ import annotations

import contextlib
import glob
import os
import sys
from pathlib import Path

_MARKER = "gpu-init.marker"


def has_gpu(platform: str = sys.platform) -> bool:
    if platform.startswith("linux"):
        return bool(glob.glob("/dev/dri/renderD*"))
    return platform in ("win32", "darwin")


def configure(data_dir: Path, version: str, env: dict[str, str] | None = None, platform: str = sys.platform) -> bool:
    """À appeler AVANT QApplication. Renvoie True si le GPU a été activé par Voktora."""
    env = os.environ if env is None else env
    choice = env.get("VOKTORA_GPU", "")
    if choice == "0" or "QT_WIDGETS_RHI" in env:        # désactivé, ou réglage explicite de l'utilisateur
        return False
    if choice != "1":
        if env.get("QT_QPA_PLATFORM", "").startswith(("offscreen", "minimal")) or not has_gpu(platform):
            return False
        with contextlib.suppress(OSError):
            if (data_dir / _MARKER).read_text(encoding="utf-8") == version:
                return False
    with contextlib.suppress(OSError):
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / _MARKER).write_text(version, encoding="utf-8")
    env["QT_WIDGETS_RHI"] = "1"
    return True


def confirm(data_dir: Path) -> None:
    """La fenêtre s'est affichée et tourne : l'initialisation graphique a réussi."""
    with contextlib.suppress(OSError):
        (data_dir / _MARKER).unlink()
