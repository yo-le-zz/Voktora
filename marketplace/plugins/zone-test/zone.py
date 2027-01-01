"""Copie d'un projet, comparaison et fusion prudente. Aucune interface."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

SKIP = {".git", "node_modules", "target", ".venv", "venv", "__pycache__"}
STATES = {"added": "ajouté", "modified": "modifié", "removed": "supprimé"}


class ZoneError(ValueError):
    """Opération refusée (message affichable)."""


def snapshot(root: Path) -> dict[str, str]:
    """{chemin relatif: empreinte} ; les liens symboliques et dossiers générés sont ignorés."""
    out = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP and not Path(folder, d).is_symlink()]
        for name in files:
            path = Path(folder, name)
            if not path.is_symlink():
                with path.open("rb") as handle:                # par blocs : un gros fichier ne remplit pas la mémoire
                    out[path.relative_to(root).as_posix()] = hashlib.file_digest(handle, "sha256").hexdigest()
    return out


def _meta(zone: Path) -> Path:
    return zone.parent / f"{zone.name}.zone.json"


def create(project: Path, base: Path) -> Path:
    if not project.is_dir():
        raise ZoneError("Projet introuvable.")
    if base.resolve().is_relative_to(project.resolve()):          # la copie se copierait elle-même sans fin
        raise ZoneError("Les zones de test ne peuvent pas être créées à l'intérieur du projet.")
    base.mkdir(parents=True, exist_ok=True)
    zone = base / f"{project.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    number = 1
    while zone.exists():
        number += 1
        zone = base / f"{project.name}-{time.strftime('%Y%m%d-%H%M%S')}-{number}"
    shutil.copytree(project, zone, symlinks=True, ignore=shutil.ignore_patterns(*SKIP))
    _meta(zone).write_text(json.dumps({"project": str(project), "files": snapshot(zone)}), encoding="utf-8")
    return zone


def read(zone: Path) -> dict:
    try:
        return json.loads(_meta(zone).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ZoneError("Cette zone de test est illisible.") from exc


def zones(project: Path, base: Path) -> list[Path]:
    found = []
    for meta in sorted(base.glob("*.zone.json"), reverse=True):
        zone = meta.with_name(meta.name.removesuffix(".zone.json"))
        if zone.is_dir() and read(zone)["project"] == str(project):
            found.append(zone)
    return found


def changes(zone: Path) -> list[tuple[str, str, bool]]:
    """[(fichier, état, conflit)] ; conflit : l'original a changé aussi depuis la copie."""
    meta = read(zone)
    before, after = meta["files"], snapshot(zone)
    original = snapshot(Path(meta["project"]))
    out = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) == after.get(name):
            continue
        state = "added" if name not in before else "removed" if name not in after else "modified"
        conflict = original.get(name) != before.get(name) and original.get(name) != after.get(name)
        out.append((name, state, conflict))
    return out


def merge(zone: Path, names: list[str], force: bool = False) -> tuple[list[str], list[str], Path]:
    """Reporte les fichiers choisis dans l'original. Retourne (reportés, conflits laissés, sauvegarde)."""
    meta = read(zone)
    project = Path(meta["project"])
    pending = {name: (state, conflict) for name, state, conflict in changes(zone)}
    backup = zone.parent / f"{zone.name}.backup-{time.strftime('%H%M%S')}"
    done, refused = [], []
    for name in names:
        if name not in pending:
            continue
        state, conflict = pending[name]
        target = project / name
        parents = [project.joinpath(*Path(name).parts[:i]) for i in range(1, len(Path(name).parts) + 1)]
        if (conflict and not force) or any(p.is_symlink() for p in parents):     # jamais à travers un lien
            refused.append(name)
            continue
        if target.is_file():                                   # l'ancienne version reste récupérable
            (backup / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup / name)
        if state == "removed":
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(zone / name, target)
        done.append(name)
    return done, refused, backup


def delete(zone: Path) -> None:
    shutil.rmtree(zone, ignore_errors=True)
    _meta(zone).unlink(missing_ok=True)
