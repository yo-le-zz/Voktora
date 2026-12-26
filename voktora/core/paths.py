"""
Voktora — core.paths
Fragment de core.py extrait lors du découpage v1.0.2 en package.
"""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

from . import constants


def is_frozen() -> bool:
    """True quand l'application tourne compilée (Nuitka) et non depuis les sources."""
    try:
        _ = __compiled__
        return True
    except NameError:
        return False


@functools.cache
def get_app_dir() -> Path:
    try:
        _ = __compiled__
        return Path(sys.executable).parent
    except NameError:
        return Path(__file__).resolve().parent.parent


def portable_requested() -> bool:
    return os.environ.get("VOKTORA_PORTABLE") == "1" or (get_app_dir() / "portable.flag").exists()


def _resolve_data_dir() -> Path:
    override = os.environ.get("VOKTORA_DATA_DIR")        # mode live (live.py) ou installation portable
    if override:
        d = Path(override)
        d.mkdir(parents=True, exist_ok=True)
        return d
    # Mode portable : `portable.flag` à côté de l'exécutable, ou VOKTORA_PORTABLE=1 → données dans « data/ » à côté de
    # l'exécutable (clé USB, dossier synchronisé…), même pour une installation système.
    if portable_requested():
        d = get_app_dir() / "data"
        try:
            d.mkdir(parents=True, exist_ok=True)
            if os.access(d, os.W_OK):
                return d
        except OSError:
            pass
        print("Voktora : mode portable demandé mais le dossier de l'application n'est pas inscriptible ; "
              "dossier de données habituel utilisé.", file=sys.stderr)
    # Sur Linux, si l'app est installée dans /opt ou /usr (non accessible en écriture),
    # on utilise le répertoire XDG standard : ~/.local/share/voktora/
    if constants.IS_LINUX:
        app_dir = get_app_dir()
        # Installé système (/opt/*, /usr/*)  → données dans ~/.local/share/voktora
        if str(app_dir).startswith("/opt/") or str(app_dir).startswith("/usr/"):
            xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
            d = xdg_data / "voktora"
            d.mkdir(parents=True, exist_ok=True)
            return d

    # Windows ou Linux dev (dossier local) → data/ à côté de l'exe
    d = get_app_dir() / "data"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:                  # application dans un dossier en lecture seule (Program Files, image disque…)
        d = _user_data_dir()
        d.mkdir(parents=True, exist_ok=True)
    return d


def _user_data_dir() -> Path:
    """Dossier de données propre à l'utilisateur, toujours inscriptible."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Voktora"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Voktora"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "voktora"


get_data_dir = functools.cache(_resolve_data_dir)


@functools.cache
def get_backups_dir() -> Path:
    b = get_data_dir() / constants.BACKUPS_DIRNAME
    b.mkdir(parents=True, exist_ok=True)
    return b


@functools.cache
def get_config_path() -> Path:
    return get_data_dir() / constants.CONFIG_FILENAME


def ensure_app_dirs() -> None:
    """Crée tous les dossiers nécessaires au démarrage (Windows + Linux)."""
    dirs = [get_data_dir(), get_backups_dir()]
    # Les thèmes sont dans le dossier de l'app (lecture seule sur Linux installé)
    # On ne tente pas de les créer si c'est /opt/
    themes_dir = get_app_dir() / "themes"
    if not (constants.IS_LINUX and (str(get_app_dir()).startswith("/opt/") or
                          str(get_app_dir()).startswith("/usr/"))):
        dirs.append(themes_dir)
    for d in dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


# ──────────────────────────────────────────────
# VALIDATION DES NOMS
# ──────────────────────────────────────────────

def validate_name(name: str) -> None:
    name = name.strip()
    if not name:
        raise ValueError("Le nom ne peut pas être vide.")
    if len(name) > constants.MAX_NAME_LENGTH:
        raise ValueError(f"Le nom est trop long ({len(name)} caractères, maximum {constants.MAX_NAME_LENGTH}).")
    if constants._NAME_FORBIDDEN_RE.search(name):
        raise ValueError(f"Le nom « {name} » contient des caractères non autorisés.")


# ──────────────────────────────────────────────
# CONFIG GLOBALE
