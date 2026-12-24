"""
Voktora — plugins.wasm_runtimes
Moteurs des plugins WebAssembly écrits dans un langage interprété. Le moteur (un module .wasm livré avec Voktora, voir
`tools/build_engines.sh`) tourne dans le même bac à sable qu'un module compilé ; il lit le code du plugin via WASI, en
lecture seule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

ENGINES_DIR = Path(__file__).with_name("engines")
ENGINES = {"quickjs": ("quickjs.wasm", None), "cpython": ("python.wasm", "pylib")}   # moteur, bibliothèque standard


class RuntimeMissing(RuntimeError):
    """Moteur absent de cette installation (message affichable)."""


def engine_path(runtime: str) -> Path:
    return ENGINES_DIR / ENGINES[runtime][0]


def prepare(parsed: Any, folder: Path) -> tuple[Path, list[tuple[Path, str]]]:
    """(module à exécuter, dossiers en lecture seule [(hôte, invité)]) pour un plugin interprété."""
    engine, library = engine_path(parsed.runtime), ENGINES[parsed.runtime][1]
    if not engine.is_file() or (library and not (ENGINES_DIR / library).is_dir()):
        raise RuntimeMissing(f"Le moteur « {parsed.runtime} » n'est pas présent dans cette installation de Voktora.")
    files = [(folder, "/plugin")]
    if library:
        files.append((ENGINES_DIR / library, "/python"))
    return engine, files
