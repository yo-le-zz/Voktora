"""
Voktora — plugins.wasm_build
`voktora plugin build <dossier>` : valide un plugin WebAssembly et, pour Rust, compile son module.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import manifest

SDK_URL = "https://github.com/yo-le-zz/Voktora"
TARGET = "wasm32-unknown-unknown"


class BuildError(RuntimeError):
    """Construction impossible (message affichable)."""


def local_sdk() -> Path | None:
    """SDK présent dans un dépôt de Voktora : utilisé à la place de la version publiée."""
    path = Path(__file__).resolve().parents[2] / "crates" / "voktora-plugin"
    return path if (path / "Cargo.toml").is_file() else None


def _target_dir(folder: Path) -> Path:
    """Hors du plugin : sinon les gigaoctets de `target/` seraient installés, publiés et signés avec lui."""
    import core
    return core.get_data_dir() / "cache" / "plugin-build" / hashlib.sha256(str(folder).encode()).hexdigest()[:16]


def _cargo_build(folder: Path, output: Path) -> None:
    cargo = shutil.which("cargo")
    if not cargo:
        raise BuildError("cargo introuvable : installez Rust (https://rustup.rs).")
    target = _target_dir(folder)
    command = [cargo, "build", "--release", "--target", TARGET, "--target-dir", str(target)]
    if sdk := local_sdk():
        command += ["--config", f'patch."{SDK_URL}".voktora-plugin.path="{sdk.as_posix()}"']
    if subprocess.run(command, cwd=folder, check=False).returncode != 0:
        raise BuildError(f"La compilation a échoué (cible installée ? `rustup target add {TARGET}`).")
    built = sorted((target / TARGET / "release").glob("*.wasm"))
    if len(built) != 1:
        raise BuildError("Module .wasm introuvable : le Cargo.toml doit déclarer crate-type = [\"cdylib\"].")
    shutil.copy2(built[0], output)


def build(folder: Path) -> Path:
    """Construit le plugin et renvoie le fichier d'entrée."""
    import json

    try:
        data = json.loads((folder / manifest.MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"plugin.json illisible : {exc}") from exc
    parsed, errors = manifest.validate(data)
    if parsed is None or parsed.lang != "wasm":
        raise BuildError(" ".join(errors) or "Ce n'est pas un plugin WebAssembly (lang « wasm »).")
    entry = folder / parsed.entry
    if parsed.runtime == "module" and (folder / "Cargo.toml").is_file():
        _cargo_build(folder, entry)
    if not entry.is_file():
        raise BuildError(f"Fichier d'entrée « {parsed.entry} » introuvable.")
    if parsed.runtime == "cpython":
        for source in folder.rglob("*.py"):
            try:
                compile(source.read_bytes(), str(source), "exec")
            except SyntaxError as exc:
                raise BuildError(f"{source.name}, ligne {exc.lineno} : {exc.msg}") from exc
    return entry


def main(argv: list[str]) -> int:
    """`argv` : les arguments après « plugin »."""
    if len(argv) != 2 or argv[0] != "build":
        print("usage : voktora plugin build <dossier du plugin>", file=sys.stderr)
        return 2
    try:
        entry = build(Path(argv[1]).resolve())
    except (BuildError, OSError) as exc:
        print(f"Voktora : {exc}", file=sys.stderr)
        return 1
    print(f"Plugin prêt : {entry} ({entry.stat().st_size} octets)")
    return 0
