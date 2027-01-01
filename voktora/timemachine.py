"""
Voktora — timemachine
Retrouver un projet tel qu'il était à une date : des points enregistrés automatiquement (option par projet), basés sur les
snapshots, avec un plafond d'espace disque. Fonctionne sans Git. Les points ne sont pris que pendant que Voktora tourne.
"""

from __future__ import annotations

import hashlib
import shutil
from datetime import datetime
from pathlib import Path

import core
import snapshots

KIND = "timemachine"
DEFAULTS = {"enabled": False, "every_min": 60, "max_mb": 500}


def settings(project: Path | str) -> dict:
    saved = _all().get(str(project), {})
    return {**DEFAULTS, **{k: saved[k] for k, default in DEFAULTS.items()
                           if k in saved and type(saved[k]) is type(default)}}     # valeur abîmée : défaut


def _all() -> dict:
    """Réglages enregistrés, quel que soit l'état du fichier de configuration."""
    saved = core.get_app_config().get(KIND, {})
    return {path: value for path, value in saved.items() if isinstance(value, dict)} if isinstance(saved, dict) else {}


def configure(project: Path | str, **changes) -> dict:
    config = core.get_app_config()
    every = _all()
    value = {**settings(project), **{k: v for k, v in changes.items() if k in DEFAULTS}}
    value["every_min"] = max(5, int(value["every_min"]))
    value["max_mb"] = max(20, int(value["max_mb"]))
    core.set_app_config({**config, KIND: {**every, str(project): value}})
    return value


def watched() -> list[str]:
    return [path for path, value in _all().items() if value.get("enabled") is True]


def fingerprint(project: Path) -> str:
    """Change dès qu'un fichier est ajouté, retiré ou modifié (chemins, tailles, dates ; contenu non relu)."""
    entries, _excluded = snapshots.collect(Path(project), include_git=False)
    digest = hashlib.sha256()
    for entry in sorted(entries, key=lambda e: e.rel):
        try:
            stat = entry.full.stat()
        except OSError:
            continue
        digest.update(f"{entry.rel}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def points(project: Path | str, automatic_only: bool = False) -> list[snapshots.SnapInfo]:
    """Points disponibles pour CE dossier, du plus ancien au plus récent (les snapshots manuels comptent aussi)."""
    project = Path(project)
    found = [s for s in snapshots.list_snaps(project)
             if snapshots.read_manifest(s.path).get("project_path") == str(project)
             and (not automatic_only or s.kind == KIND)]
    return sorted(found, key=lambda s: (s.timestamp, s.version))


def when(snap: snapshots.SnapInfo) -> datetime:
    return datetime.strptime(snap.timestamp, "%Y%m%d_%H%M%S")


def at(project: Path | str, moment: datetime) -> snapshots.SnapInfo | None:
    """Dernier point pris avant `moment`, ou None : le projet n'était pas encore historisé."""
    return next((s for s in reversed(points(project)) if when(s) <= moment), None)


def capture(project: Path | str, force: bool = False, cancel=None) -> Path | None:
    """Enregistre un point si le projet a changé ; applique ensuite le plafond d'espace."""
    project = Path(project)
    if not project.is_dir():
        return None
    state = fingerprint(project)
    existing = points(project)
    if not force and existing and snapshots.read_manifest(existing[-1].path).get("note") == state:
        return None
    made = snapshots.create(project, "Time machine", cancel=cancel, note=state, include_git=False, kind=KIND)
    trim(project)
    return made


def trim(project: Path | str) -> int:
    """Supprime les plus anciens points AUTOMATIQUES au-delà du plafond ; le dernier est toujours gardé."""
    limit = settings(project)["max_mb"] * 1024 * 1024
    automatic = points(project, automatic_only=True)
    total = sum(s.path.stat().st_size for s in automatic)
    removed = 0
    while total > limit and len(automatic) > 1:
        oldest = automatic.pop(0)
        total -= oldest.path.stat().st_size
        snapshots.delete_snap(oldest.path)
        removed += 1
    return removed


def used_bytes(project: Path | str) -> int:
    return sum(s.path.stat().st_size for s in points(project, automatic_only=True))


def changes(project: Path | str, snap: snapshots.SnapInfo) -> dict[str, str]:
    """Ce que ce point a changé par rapport au précédent."""
    every = points(project)
    index = next((i for i, s in enumerate(every) if s.path == snap.path), 0)
    return snapshots.diff_snaps(every[index - 1].path, snap.path) if index else {}


def rebuild(snap: snapshots.SnapInfo, destination: Path | str) -> Path:
    """Reconstitue le point dans un NOUVEAU dossier : l'original n'est jamais touché."""
    return snapshots.restore(snap.path, Path(destination), overwrite=False)


def due(now: datetime | None = None) -> list[str]:
    """Projets suivis dont l'intervalle est écoulé."""
    now = now or datetime.now()
    out = []
    for project in watched():
        automatic = points(project, automatic_only=True)
        if Path(project).is_dir() and (not automatic or (now - when(automatic[-1])).total_seconds()
                                       >= settings(project)["every_min"] * 60):
            out.append(project)
    return out


def capture_due() -> int:
    """Passe périodique (hors du fil graphique) : un projet en échec n'arrête pas les autres."""
    made = 0
    for project in due():
        try:
            made += capture(project) is not None
        except (OSError, core.OperationCancelled, shutil.Error, ValueError) as exc:
            print(f"Voktora : time machine, {project} : {exc}")
    return made
