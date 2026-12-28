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
STYLES = {"doux": "Doux (arrondi, aéré)", "net": "Net (angles droits)", "compact": "Compact (dense)"}
ICON_PACKS = {"standard": "Standard", "contour": "Contour", "plein": "Plein"}
ICON_TINTS = {"texte": "Couleur du texte", "accent": "Couleur d'accent"}
# rayon, marge verticale, marge horizontale des widgets
_METRICS = {"doux": (8, 7, 14), "net": (0, 6, 12), "compact": (4, 3, 8)}
CATALOG_LIMIT = 256 * 1024
COLOR_KEYS = {"blue": "Accent", "base": "Fond", "mantle": "Panneaux", "text": "Texte"}
MAX_FILE = 16 * 1024
_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,39}\Z")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def _skin(ident, name, description, layout, sidebar="left", theme="sobre", style="doux", icons="standard",
          tint="texte", colors=None, spotlight=False) -> dict:
    return {"id": ident, "name": name, "description": description, "layout": layout, "sidebar": sidebar,
            "theme": theme, "style": style, "icons": icons, "tint": tint, "colors": dict(colors or {}), "spotlight": spotlight}


BUILTIN = {s["id"]: s for s in (
    _skin("sobre", "Sobre", "Cartes ou liste, l'essentiel.", "grid"),
    _skin("galaxie", "Galaxie", "Les projets sont des étoiles regroupées par langage : tournez, zoomez, entrez.",
          "galaxy", "hidden", icons="contour", tint="accent",
          colors={"base": "#0b0d14", "mantle": "#121521", "blue": "#8fa8ff"}),
    _skin("bureau", "Bureau", "Des fenêtres qu'on déplace, superpose et range librement.", "desk"),
    _skin("ville", "Ville", "Un quartier par langage ; la hauteur suit la taille, les fenêtres allumées l'activité.",
          "city", "right", icons="plein", colors={"blue": "#d9bd7a"}),
    _skin("cockpit", "Cockpit", "Tout au clavier : flèches, Entrée, Espace, et une fiche du projet visé.",
          "cockpit", "hidden", style="compact", icons="contour",
          colors={"base": "#101314", "mantle": "#171b1c", "blue": "#6fbfb4"}),
    _skin("frise", "Frise", "Les projets placés dans l'ordre de leur dernière modification.", "timeline", style="net"),
)}


class SkinError(ValueError):
    """Skin refusé (message affichable)."""


def validate(data: object) -> dict:
    """Skin nettoyé ; toute clé ou valeur inconnue est refusée."""
    if not isinstance(data, dict) or set(data) - set(_skin("", "", "", "")):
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
    style, icons, tint = data.get("style", "doux"), data.get("icons", "standard"), data.get("tint", "texte")
    if style not in STYLES or icons not in ICON_PACKS or tint not in ICON_TINTS:
        raise SkinError("Style ou pack d'icônes inconnu.")
    spotlight = data.get("spotlight", False)
    if not isinstance(spotlight, bool):
        raise SkinError("« spotlight » est un booléen.")
    return _skin(ident, name, description, data["layout"], data.get("sidebar", "left"), theme, style, icons, tint,
                 colors, spotlight)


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


def radius() -> int:
    return _METRICS[current()["style"]][0]


def stylesheet(colors: dict) -> str:
    """Habillage de TOUS les widgets (fenêtres, onglets, champs), ajouté après le thème."""
    r, pad_y, pad_x = _METRICS[current()["style"]]

    def c(key: str) -> str:
        return colors.get(key, "#888888")

    return f"""
QPushButton {{ border-radius: {r}px; padding: {pad_y}px {pad_x}px; border: 1px solid {c("surface0")}; }}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ border-radius: {r}px;
    padding: {max(2, pad_y - 1)}px 9px; border: 1px solid {c("surface0")}; }}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border-color: {c("blue")}; }}
QGroupBox {{ border: 1px solid {c("surface0")}; border-radius: {r + 2}px; margin-top: 22px; padding: 10px; }}
QGroupBox::title {{ color: {c("text")}; padding: 0 4px; left: 8px; }}
QListWidget, QTreeWidget, QTableWidget {{ border-radius: {r}px; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {c("surface0")}; border-radius: 0; }}
QTabBar::tab {{ background: transparent; border: none; border-bottom: 2px solid transparent; border-radius: 0;
    padding: {pad_y + 1}px {pad_x}px; margin-right: 4px; }}
QTabBar::tab:selected {{ background: transparent; color: {c("text")}; border-bottom: 2px solid {c("blue")}; }}
QMenu {{ border-radius: {r}px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; }}
QScrollBar::handle {{ background: {c("surface1")}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QSplitter::handle {{ background: {c("surface0")}; }}
"""


def parse_catalog(raw: bytes) -> list[dict]:
    """Skins valides d'un catalogue ; les entrées refusées sont ignorées."""
    try:
        data = json.loads(raw.decode("utf-8"))
        entries = data["skins"] if data.get("version") == 1 else None
    except (UnicodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise SkinError("Catalogue de skins illisible.") from exc
    if not isinstance(entries, list):
        raise SkinError("Format de catalogue inconnu.")
    found = []
    for entry in entries[:200]:
        try:
            skin = validate(entry)
        except (SkinError, TypeError):
            continue
        if skin["id"] not in BUILTIN:
            found.append(skin)
    return found


def fetch_catalog() -> list[dict]:
    """Catalogue en ligne (HTTPS, données uniquement). Bloquant : à appeler hors du fil graphique."""
    from plugins import market
    try:
        raw = market._fetch(f"{market.base_url()}/skins/index.json", limit=CATALOG_LIMIT)
    except market.MarketError as exc:
        raise SkinError(str(exc)) from exc
    return parse_catalog(raw)
