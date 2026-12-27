"""Retire d'un paquet Nuitka les modules Qt que l'écran Qt Quick n'utilise pas.

    python tools/prune_qml.py <dossier de l'exécutable>

Le greffon « qml » de Nuitka embarque TOUT Qt (dont WebEngine, environ 200 Mo). Voktora n'importe que QtQuick,
QtQuick.Controls.Basic et QtQuick.Layouts. Appelé par tools/bundle_wasm.py, donc par tous les scripts de build.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

KEEP_QML = {"Qt", "QtCore", "QtQml", "QtQuick"}                 # premier niveau sous qml/
KEEP_QUICK = {"Controls", "Layouts", "Templates", "Window"}     # sous qml/QtQuick/
STYLES = ("Material", "Imagine", "Universal", "Fusion", "FluentWinUI3", "macOS", "iOS", "Windows", "designer")
_UNUSED = re.compile(
    r"^(lib)?Qt6?(WebEngine|WebView|WebChannel|WebSockets|Quick3D|3D|Charts|Graphs|DataVisualization|Multimedia|"
    r"SpatialAudio|Location|Positioning|Pdf|TextToSpeech|Sensors|Scxml|StateMachine|RemoteObjects|QuickTest|"
    r"VirtualKeyboard|QuickTimeline|QuickControls2(Material|Imagine|Universal|Fusion|FluentWinUI3|MacOS|IOS|Windows)|QuickParticles|QuickDialogs|QuickEffects|QuickVectorImage|LabsFolderListModel)",
    re.IGNORECASE)


def _size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else path.stat().st_size


def prune(dest: Path) -> int:
    """Supprime l'inutile et renvoie le nombre d'octets libérés."""
    victims: list[Path] = []
    for qml in [p for p in dest.rglob("qml") if p.is_dir() and (p / "QtQuick").is_dir()]:
        victims += [p for p in qml.iterdir() if p.is_dir() and p.name not in KEEP_QML]
        victims += [p for p in (qml / "QtQuick").iterdir() if p.is_dir() and p.name not in KEEP_QUICK]
        victims += [qml / "QtQuick" / "Controls" / style for style in STYLES]
    victims += [p for p in dest.rglob("*") if p.is_file() and _UNUSED.match(p.name)]
    victims += [p for p in dest.rglob("*") if p.name in ("QtWebEngineProcess", "QtWebEngineProcess.exe",
                                                         "qtwebengine_locales", "resources.pak")]
    freed = 0
    for path in victims:
        if not path.exists():
            continue
        freed += _size(path)
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    return freed


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        raise SystemExit(__doc__)
    print(f"Modules Qt inutiles retirés : {prune(Path(sys.argv[1])) / 1048576:.1f} Mo")
