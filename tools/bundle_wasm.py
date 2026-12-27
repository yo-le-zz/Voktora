"""Ajoute le moteur WebAssembly à un paquet compilé avec Nuitka.

    python tools/bundle_wasm.py <dossier de l'exécutable>

`wasmtime` est copié tel quel (et non compilé par Nuitka : ses liaisons générées sont très longues à compiler),
avec la seule bibliothèque native de la plateforme, puis les moteurs JavaScript et Python. Les options Nuitka correspondantes sont
dans les commentaires « nuitka-project » en tête de voktora/main.py.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def bundle(dest: Path) -> int:
    """Copie wasmtime et les moteurs dans `dest` ; renvoie le nombre d'octets ajoutés."""
    import wasmtime  # absent = échec : un paquet sans moteur serait incomplet

    targets = [dest / "wasmtime", dest / "plugins" / "engines"]
    shutil.copytree(Path(wasmtime.__file__).parent, targets[0], dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyi", "include"))
    shutil.copytree(ROOT / "voktora" / "plugins" / "engines", targets[1], dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("src", "__pycache__"))
    return sum(p.stat().st_size for folder in targets for p in folder.rglob("*") if p.is_file())


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        raise SystemExit(__doc__)
    print(f"Moteur WebAssembly ajouté : {bundle(Path(sys.argv[1])) / 1048576:.1f} Mo")
    sys.path.insert(0, str(ROOT / "tools"))
    from prune_qml import prune  # même point de passage pour les quatre scripts de build
    print(f"Modules Qt inutiles retirés : {prune(Path(sys.argv[1])) / 1048576:.1f} Mo")
