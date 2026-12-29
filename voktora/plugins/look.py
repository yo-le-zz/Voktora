"""
Voktora — plugins.look
Apparence commune des plugins : une couleur par plugin, des noms sans « _ », et un cadre moderne autour de leurs écrans.
Appliquée par l'application : un plugin n'a rien à changer.
"""

from __future__ import annotations

import hashlib
import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QFrame, QGroupBox, QHBoxLayout, QLabel, QTabWidget, QVBoxLayout, QWidget

# teintes moyennes : lisibles sur fond sombre comme sur fond clair
ACCENTS = ("#4f8ef7", "#14a8a0", "#2fa968", "#c98a12", "#e8703a", "#e2556b", "#d0579f", "#9b6ee8", "#6d7cf0",
           "#1f9ccf", "#7ea32b", "#c05fc9")
_UNDERSCORE = re.compile(r"(?<=[^\W_])_(?=[^\W_])")


def accent(plugin_id: str) -> str:
    """Couleur stable d'un plugin."""
    return ACCENTS[hashlib.sha256(plugin_id.encode()).digest()[0] % len(ACCENTS)]


# termes où le « _ » fait partie du sens
_KEPT = re.compile(r"((?:screaming_)?snake_case)", re.IGNORECASE)


def pretty(text: str) -> str:
    """« mon_super_plugin » → « mon super plugin » (« __init__ » et « snake_case » restent intacts). Affichage seulement."""
    parts = _KEPT.split(text or "")
    return "".join(part if i % 2 else _UNDERSCORE.sub(" ", part) for i, part in enumerate(parts))


def tile(plugin_id: str, name: str, size: int = 40) -> QPixmap:
    """Pastille carrée de la couleur du plugin, avec ses initiales."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(accent(plugin_id)))
    painter.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    words = [w for w in re.split(r"[\s_\-]+", name) if w]
    initials = "".join(w[0] for w in words[:2]).upper() or "?"
    font = QFont(painter.font())
    font.setPixelSize(int(size * (0.5 if len(initials) == 1 else 0.4)))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, initials)
    painter.end()
    return pixmap


def tile_icon(plugin_id: str, name: str) -> QIcon:
    return QIcon(tile(plugin_id, name, 32))


def sheet(color: str) -> str:
    r, g, b = QColor(color).red(), QColor(color).green(), QColor(color).blue()
    soft = f"rgba({r},{g},{b},38)"
    return f"""
QFrame#pluginHead {{ border: none; border-bottom: 2px solid {color}; background: {soft}; }}
QFrame#pluginHead QLabel {{ background: transparent; border: none; }}
QLabel#pluginTitle {{ color: {color}; font-size: 17px; font-weight: 700; }}
QLabel#pluginSub {{ font-size: 11px; }}
QGroupBox {{ border: 1px solid {soft}; border-left: 3px solid {color}; }}
QGroupBox::title {{ color: {color}; font-weight: 700; }}
QPushButton:hover {{ border-color: {color}; background: {soft}; }}
QPushButton:checked, QPushButton:default {{ background: {color}; color: #ffffff; border-color: {color}; }}
QTabBar::tab:selected {{ color: {color}; border-bottom: 2px solid {color}; }}
QHeaderView::section {{ color: {color}; font-weight: 700; border: none; border-bottom: 2px solid {soft}; padding: 6px; }}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border-color: {color}; }}
QProgressBar::chunk {{ background: {color}; }}
QListWidget::item:selected, QTreeWidget::item:selected, QTableWidget::item:selected {{ background: {soft}; color: palette(text); }}
"""


def polish(root: QWidget) -> None:
    """Retire les « _ » des titres de groupes et d'onglets construits par le plugin."""
    for box in root.findChildren(QGroupBox):
        box.setTitle(pretty(box.title()))
    for tabs in root.findChildren(QTabWidget):
        for index in range(tabs.count()):
            tabs.setTabText(index, pretty(tabs.tabText(index)))


def frame(info, title: str, content: QWidget) -> QWidget:
    """Écran d'un plugin : bandeau coloré (pastille, nom, version) puis son contenu."""
    box = QWidget()
    box.setObjectName("pluginFrame")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    head = QFrame()
    head.setObjectName("pluginHead")
    row = QHBoxLayout(head)
    row.setContentsMargins(14, 10, 14, 10)
    row.setSpacing(12)
    mark = QLabel()
    mark.setPixmap(tile(info.id, info.name))
    row.addWidget(mark)
    texts = QVBoxLayout()
    texts.setSpacing(0)
    owner = "" if pretty(info.name) == pretty(title) else f"{pretty(info.name)} · "     # pas deux fois le même nom
    for text, name in ((pretty(title), "pluginTitle"), (f"{owner}version {info.version} · {info.author}", "pluginSub")):
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        texts.addWidget(label)
    row.addLayout(texts, 1)
    layout.addWidget(head)
    layout.addWidget(content, 1)
    polish(content)
    box.setStyleSheet(sheet(accent(info.id)))
    return box
