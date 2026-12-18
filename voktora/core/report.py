"""
Voktora — core.report
Rapport de diagnostic à joindre à une demande d'aide : versions, système, composants natifs, état de lancement.

Ne contient AUCUN secret : ni configuration, ni jetons, ni noms de projets, ni contenu du journal.
Le dossier personnel est remplacé par « ~ ».
"""

from __future__ import annotations

import contextlib
import json
import locale
import os
import platform
import sys
from pathlib import Path

from . import constants


def _anonymize(text: str) -> str:
    home = str(Path.home())
    return text.replace(home, "~") if home and home != "/" else text


def _qt_versions() -> str:
    try:
        import PySide6
        from PySide6 import QtCore
        return f"PySide6 {PySide6.__version__}, Qt {QtCore.qVersion()}"
    except ImportError:
        return "PySide6 absent"


def _size(path: Path) -> str:
    try:
        from . import native
        _disk, files = native.disk_usage(path)
        bytes_, _ = native.tree_size(path)
        return f"{bytes_ / 1_048_576:.1f} Mo, {files} fichiers"
    except Exception:                                    # noqa: BLE001 — le rapport ne doit jamais échouer
        return "inconnue"


def build_report() -> str:
    from . import gpu, native, paths, safe_mode
    data_dir = paths.get_data_dir()
    lines = [
        f"Voktora {constants.APP_VERSION}",
        f"Système : {platform.system()} {platform.release()} ({platform.machine()})",
        f"Python : {platform.python_version()} ({'compilé' if getattr(sys, 'frozen', False) or '__compiled__' in globals() else 'sources'})",
        f"Interface : {_qt_versions()}",
        f"Langue : {locale.getlocale()[0] or 'inconnue'}",
        f"Extension Rust : {native.native_backend()}" + (f" {native.native_version()}" if native.native_available() else ""),
        f"Affichage : QT_QPA_PLATFORM={os.environ.get('QT_QPA_PLATFORM', '(auto)')}, "
        f"GPU={'oui' if os.environ.get('QT_WIDGETS_RHI') == '1' else 'non'}"
        f" (matériel détecté : {'oui' if gpu.has_gpu() else 'non'})",
        f"Mode sécurisé : {'oui (' + safe_mode.reason() + ')' if safe_mode.active() else 'non'}",
        f"Dossier de données : {_anonymize(str(data_dir))} ({_size(data_dir)})",
    ]
    with contextlib.suppress(Exception):
        state = json.loads((data_dir / "cache" / "launch-state.json").read_text(encoding="utf-8"))
        lines.append(f"Arrêts anormaux consécutifs : {int(state.get('unclean', 0))}")
    with contextlib.suppress(Exception):
        from plugins import runtime
        folder = runtime.plugins_dir()
        names = sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
        lines.append(f"Plugins installés ({len(names)}) : {', '.join(names) or 'aucun'}")
    return _anonymize("\n".join(lines)) + "\n"
