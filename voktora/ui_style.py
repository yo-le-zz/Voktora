"""
Voktora — ui_style
Habillage des widgets qui suit le thème ET le skin actifs.

Beaucoup de fenêtres écrivent encore des couleurs en dur (la palette sombre « Sobre ») : elles sont traduites ici dans
les couleurs du thème courant, et les marges des boîtes de dialogue sont harmonisées.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QDialog, QWidget

# palette écrite en dur dans les fenêtres -> rôle dans le thème
_ROLES = {"#16171a": "base", "#1b1d21": "mantle", "#111215": "crust", "#2a2d33": "surface0", "#363a42": "surface1",
          "#454a54": "surface2", "#7d828c": "overlay0", "#9298a3": "overlay1", "#e6e7ea": "text",
          "#c4c7cd": "subtext1", "#a7abb4": "subtext0", "#7c9cf5": "blue", "#9ab2f8": "lavender", "#6aa8e8": "sapphire",
          "#7fbfe0": "sky", "#6fbfb4": "teal", "#7cc096": "green", "#d9bd7a": "yellow", "#d99f75": "peach",
          "#e07c82": "red", "#a995d6": "mauve"}
_HEX = re.compile("|".join(_ROLES), re.IGNORECASE)


def retint(sheet: str, colors: dict) -> str:
    """Remplace la palette sombre par les couleurs du thème, en une seule passe (pas de remplacement en chaîne)."""
    return _HEX.sub(lambda m: colors.get(_ROLES[m.group().lower()], m.group()), sheet)


def page_sheet(c: dict, radius: int) -> str:
    """Barre latérale et page projet (repérées par leur nom d'objet)."""
    return f"""
QWidget#sidebar {{ background: {c["mantle"]}; }}
QLabel#brandMark {{ background: {c["blue"]}; color: {c["base"]}; border-radius: {radius}px; font-size: 16px; font-weight: 700; }}
QLabel#appTitle {{ font-size: 15px; font-weight: 700; background: transparent; }}
QLabel#appSub {{ color: {c["overlay0"]}; font-size: 11px; background: transparent; }}
QPushButton#navItem {{ text-align: left; border: none; background: transparent; padding: 8px 10px; border-radius: {radius}px; }}
QPushButton#navItem:hover {{ background: {c["surface0"]}; }}
QPushButton#navItem:checked {{ background: {c["surface0"]}; color: {c["blue"]}; font-weight: 600; }}
QFrame#card {{ background: {c["base"]}; border: 1px solid {c["surface0"]}; border-radius: {radius + 2}px; }}
QFrame#card QLabel {{ background: transparent; border: none; }}
QLabel#statValue {{ font-size: 17px; font-weight: 700; }}
QLabel#statName {{ color: {c["overlay0"]}; font-size: 10px; }}
QWidget#projectPanelHeader {{ background: {c["mantle"]}; border-bottom: 1px solid {c["surface0"]}; }}
QWidget#projectPanelHeader QLabel {{ background: transparent; }}
QLabel#projectIcon {{ border: 1px solid {c["surface1"]}; border-radius: {radius}px; padding: 0; }}
QLabel#projectName {{ font-size: 20px; font-weight: 700; }}
QLabel#projectPath {{ color: {c["overlay0"]}; font-size: 11px; }}
QLabel#pill, QLabel#pillAccent, QLabel#pillStatus {{ border-radius: {radius}px; padding: 3px 10px; font-size: 11px;
    border: 1px solid {c["surface1"]}; }}
QLabel#pillAccent {{ border-color: {c["blue"]}; color: {c["blue"]}; }}
QLabel#pillStatus {{ border-color: {c["green"]}; color: {c["green"]}; }}
"""


class _Styler(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.colors: dict = {}

    def dress(self, widget: QWidget) -> None:
        sheet = widget.styleSheet()
        if sheet:
            original = widget.property("vkSheet")
            if original is None or sheet != widget.property("vkApplied"):   # première fois, ou modifiée depuis
                original = sheet
                widget.setProperty("vkSheet", original)
            wanted = retint(original, self.colors)
            widget.setProperty("vkApplied", wanted)
            if wanted != sheet:
                widget.setStyleSheet(wanted)
        if isinstance(widget, QDialog) and widget.layout() and not widget.property("vkSpaced"):
            widget.setProperty("vkSpaced", True)
            margins = widget.layout().contentsMargins()
            widget.layout().setContentsMargins(*(max(16, m) for m in (margins.left(), margins.top(),
                                                                         margins.right(), margins.bottom())))

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, QWidget):
            self.dress(obj)
        return False


_styler: _Styler | None = None


def apply(app: QApplication, colors: dict) -> None:
    """Installe le filtre (une fois) et rhabille les widgets déjà créés."""
    global _styler
    if _styler is None or _styler.parent() is not app:
        _styler = _Styler(app)
        app.installEventFilter(_styler)
    _styler.colors = dict(colors)
    for widget in app.allWidgets():
        _styler.dress(widget)
