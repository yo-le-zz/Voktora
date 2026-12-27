"""
Voktora — skins
Un skin assemble une disposition de l'écran des projets, un thème, des couleurs et la place de la barre latérale.
C'est une DONNÉE (JSON) : les dispositions sont celles livrées avec Voktora, un skin importé n'exécute aucun code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import core

DEFAULT_SKIN = "sobre"
LAYOUTS = {"grid": "Cartes et liste", "galaxy": "Galaxie 3D", "desk": "Bureau flottant", "city": "Ville",
           "cockpit": "Cockpit clavier", "timeline": "Frise du temps"}
SIDEBARS = {"left": "À gauche", "right": "À droite", "hidden": "Masquée"}
COLOR_KEYS = {"blue": "Accent", "base": "Fond", "mantle": "Panneaux", "text": "Texte"}
MAX_FILE = 16 * 1024
_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,39}\Z")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def _skin(ident, name, description, layout, sidebar="left", theme="sobre", **colors) -> dict:
    return {"id": ident, "name": name, "description": description, "layout": layout, "sidebar": sidebar,
            "theme": theme, "colors": colors}


BUILTIN = {s["id"]: s for s in (
    _skin("sobre", "Sobre", "Cartes ou liste, l'essentiel.", "grid"),
    _skin("galaxie", "Galaxie", "Les projets sont des étoiles regroupées par langage : tournez, zoomez, entrez.",
          "galaxy", "hidden", base="#0b0d14", mantle="#121521", blue="#8fa8ff"),
    _skin("bureau", "Bureau", "Des fenêtres qu'on déplace, superpose et range librement.", "desk", "left"),
    _skin("ville", "Ville", "Un quartier par langage ; la hauteur suit la taille, les fenêtres allumées l'activité.",
          "city", "right", blue="#d9bd7a"),
    _skin("cockpit", "Cockpit", "Tout au clavier : flèches, Entrée, Espace, et une fiche du projet visé.",
          "cockpit", "hidden", base="#101314", mantle="#171b1c", blue="#6fbfb4"),
    _skin("frise", "Frise", "Les projets placés dans l'ordre de leur dernière modification.", "timeline"),
)}


class SkinError(ValueError):
    """Skin refusé (message affichable)."""


def validate(data: object) -> dict:
    """Skin nettoyé ; toute clé ou valeur inconnue est refusée."""
    if not isinstance(data, dict) or set(data) - {"id", "name", "description", "layout", "sidebar", "theme", "colors"}:
        raise SkinError("Format de skin invalide ou clé inconnue.")
    ident, name = data.get("id"), data.get("name")
    if not isinstance(ident, str) or not _ID.match(ident):
        raise SkinError("Identifiant invalide (a-z, 0-9, tirets).")
    if not isinstance(name, str) or not 0 < len(name) <= 60:
        raise SkinError("Nom manquant ou trop long.")
    description, theme, colors = data.get("description", ""), data.get("theme", "sobre"), data.get("colors", {})
    if not isinstance(description, str) or len(description) > 200 or not isinstance(theme, str) or len(theme) > 60:
        raise SkinError("Description ou thème invalide.")
    if data.get("layout") not in LAYOUTS or data.get("sidebar", "left") not in SIDEBARS:
        raise SkinError("Disposition ou barre latérale inconnue.")
    if not isinstance(colors, dict) or set(colors) - set(COLOR_KEYS) or not all(
            isinstance(v, str) and _COLOR.match(v) for v in colors.values()):
        raise SkinError("Couleurs : clés connues et format #rrggbb uniquement.")
    return _skin(ident, name, description, data["layout"], data.get("sidebar", "left"), theme, **colors)


def user_dir() -> Path:
    return core.get_data_dir() / "skins"


def all_skins() -> dict[str, dict]:
    found = dict(BUILTIN)
    for path in sorted(user_dir().glob("*.json")):
        try:
            skin = load_file(path)
        except SkinError:
            continue                                       # un fichier abîmé n'empêche pas les autres
        if skin["id"] not in BUILTIN:
            found[skin["id"]] = skin
    return found


def load_file(path: Path) -> dict:
    try:
        if path.stat().st_size > MAX_FILE:
            raise SkinError("Fichier de skin trop grand.")
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SkinError(f"Skin illisible : {exc}") from exc


def save(skin: dict) -> dict:
    """Enregistre un skin personnel (les skins livrés ne sont pas remplaçables)."""
    clean = validate(skin)
    if clean["id"] in BUILTIN:
        raise SkinError("Cet identifiant est celui d'un skin livré avec Voktora.")
    user_dir().mkdir(parents=True, exist_ok=True)
    (user_dir() / f"{clean['id']}.json").write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean


def delete(ident: str) -> None:
    if ident not in BUILTIN and _ID.match(ident):
        (user_dir() / f"{ident}.json").unlink(missing_ok=True)


def current() -> dict:
    """Skin actif, avec les retouches de l'utilisateur."""
    config = core.get_app_config()
    chosen = config.get("skin") if isinstance(config.get("skin"), dict) else {}
    skin = dict(all_skins().get(chosen.get("id", ""), BUILTIN[DEFAULT_SKIN]))
    overrides = chosen.get("overrides")
    if isinstance(overrides, dict):
        try:
            skin = validate({**skin, **overrides})
        except SkinError:
            pass
    return skin


def apply(ident: str, overrides: dict | None = None) -> dict:
    """Active un skin (et son thème). `overrides` : parties retouchées (layout, sidebar, theme, colors)."""
    base = all_skins().get(ident)
    if base is None:
        raise SkinError(f"Skin introuvable : {ident}")
    skin = validate({**base, **(overrides or {})})
    core.set_app_config({**core.get_app_config(), "theme": skin["theme"],
                         "skin": {"id": ident, "overrides": dict(overrides or {})}})
    return skin
