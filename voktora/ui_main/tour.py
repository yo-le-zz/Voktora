"""Voktora — ui_main.tour : visite guidée. La fenêtre est grisée, sauf l'élément expliqué."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class Tour(QWidget):
    """`steps` : (titre, texte, fonction qui donne le widget à montrer ou None)."""

    finished = Signal()

    def __init__(self, window: QWidget, steps: list[tuple[str, str, Callable[[], QWidget | None]]]):
        super().__init__(window)
        self.steps, self.index = steps, 0
        self.setFocusPolicy(Qt.StrongFocus)
        self.bubble = QFrame(self)
        self.bubble.setObjectName("card")
        self.bubble.setFixedWidth(330)
        layout = QVBoxLayout(self.bubble)
        self.title, self.text, self.count = QLabel(), QLabel(), QLabel()
        self.title.setStyleSheet("font-size: 17px; font-weight: 700; color: #4f8ef7; background: transparent;")
        self.text.setWordWrap(True)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        row = QHBoxLayout()
        row.addWidget(self.count, 1)
        self.skip = QPushButton("Passer")
        self.previous = QPushButton("Retour")
        self.next = QPushButton("Suivant")
        self.next.setObjectName("primary")
        for button, slot in ((self.skip, self.stop), (self.previous, lambda: self.go(self.index - 1)),
                             (self.next, lambda: self.go(self.index + 1))):
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        window.installEventFilter(self)

    def start(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.go(0)

    def go(self, index: int) -> None:
        if index >= len(self.steps):
            self.stop()
            return
        self.index = max(0, index)
        title, text, _target = self.steps[self.index]
        self.title.setText(title)
        self.text.setText(text)
        self.count.setText(f"{self.index + 1} / {len(self.steps)}")
        self.previous.setVisible(self.index > 0)
        self.next.setText("Terminer" if self.index == len(self.steps) - 1 else "Suivant")
        self._place()

    def stop(self) -> None:
        self.parentWidget().removeEventFilter(self)
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def hole(self) -> QRect:
        widget = self.steps[self.index][2]()
        if widget is None or not widget.isVisible():
            return QRect()
        return QRect(widget.mapTo(self.parentWidget(), QPoint(0, 0)), widget.size()).adjusted(-6, -6, 6, 6)

    def _place(self) -> None:
        self.bubble.adjustSize()
        hole, w, h = self.hole(), self.bubble.width(), self.bubble.sizeHint().height()
        if hole.isNull():
            x, y = (self.width() - w) // 2, (self.height() - h) // 2
        else:
            x = hole.right() + 14 if hole.right() + 14 + w < self.width() else hole.right() - w
            y = hole.top() if hole.right() + 14 + w < self.width() else hole.bottom() + 14
            if y + h > self.height():
                y = hole.top() - h - 14
        self.bubble.setGeometry(max(8, min(x, self.width() - w - 8)), max(8, min(y, self.height() - h - 8)), w, h)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        hole = self.hole()
        if not hole.isNull():
            cut = QPainterPath()
            cut.addRoundedRect(QRectF(hole), 10, 10)
            shade = shade.subtracted(cut)
        painter.fillPath(shade, QColor(0, 0, 0, 165))
        if not hole.isNull():
            painter.setPen(QPen(QColor("#4f8ef7"), 2))
            painter.drawRoundedRect(QRectF(hole), 10, 10)

    def mousePressEvent(self, event):
        if self.hole().contains(event.position().toPoint()):     # cliquer l'élément montré passe à la suite
            self.go(self.index + 1)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.stop()
        elif event.key() in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter):
            self.go(self.index + 1)
        elif event.key() == Qt.Key_Left:
            self.go(self.index - 1)

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
            self._place()
        return False


def main_window_steps(window) -> list:
    nav = window._nav                                       # noqa: SLF001 - visite de cette fenêtre
    return [
        ("Vos projets", "Cliquez un projet pour l'ouvrir. Le rond en haut à droite d'un projet passe en mode sélection, "
         "pour agir sur plusieurs à la fois.", lambda: window._browser),
        ("Navigation", "Revenir aux projets, à tout moment.", lambda: nav["projects"]),
        ("Skins", "Galaxie 3D, bureau flottant, ville, cockpit, frise : essayez-les.", lambda: nav["skins"]),
        ("Plugins", "Code Inspector, Mon bilan, Sandbox, Zone de test… s'installent ici, depuis le marketplace.",
         lambda: nav["plugins"]),
        ("Réglages", "Dossiers, Git, IA et le reste.", lambda: nav["settings"]),
        ("C'est parti", "Cette visite se relance depuis Aide → « Visite guidée ».", lambda: None),
    ]
