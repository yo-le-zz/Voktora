"""Tableau de bord néon : score du projet, graphe des fichiers (4 formes, 4 thèmes), fiche de chaque fichier."""

from __future__ import annotations

import math
from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..services import health as health_mod
from ..services import shapes

# fond, liens, texte, couleurs des langages, (bon, moyen, mauvais)
THEMES = {
    "Néon cyan": ("#0a0f1a", "#22d3ee", "#dbeafe", ("#22d3ee", "#34d399", "#60a5fa", "#a78bfa"),
                  ("#34d399", "#facc15", "#fb7185")),
    "Synthwave": ("#130a1f", "#d946ef", "#fae8ff", ("#f472b6", "#22d3ee", "#c084fc", "#fb923c"),
                  ("#22d3ee", "#fb923c", "#f43f5e")),
    "Matrix": ("#040a06", "#22c55e", "#dcfce7", ("#4ade80", "#a3e635", "#2dd4bf", "#86efac"),
               ("#4ade80", "#d9f99d", "#f87171")),
    "Clair": ("#f8fafc", "#64748b", "#0f172a", ("#0369a1", "#047857", "#6d28d9", "#b45309"),
              ("#047857", "#b45309", "#be123c")),
}
MAX_NODES = 400
SPIN_NODES = 120          # au-delà, la sphère ne tourne qu'à la souris (processeur)


def score_color(score: int, theme: str) -> QColor:
    good, medium, bad = THEMES[theme][4]
    return QColor(good if score >= 75 else medium if score >= 45 else bad)


class NeonGraph(QWidget):
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 320)
        self.setMouseTracking(True)
        self.health: health_mod.Health | None = None
        self.theme, self.shape, self.by_score = "Néon cyan", "network", True
        self.selected, self.hovered, self.needle = "", "", ""
        self.zoom, self.pan, self.angle = 1.0, QPointF(0, 0), 0.6
        self._pos: dict = {}
        self._names: list[str] = []
        self._press = self._last = None
        self._spin = QTimer(self)
        self._spin.timeout.connect(self._turn)

    def set_data(self, health: health_mod.Health) -> None:
        self.health = health
        files = sorted(health.files.values(), key=lambda f: (f.score, -f.loc, f.path))
        self._names = [f.path for f in files[:MAX_NODES]]          # les plus fragiles d'abord
        self.selected, self.zoom, self.pan = "", 1.0, QPointF(0, 0)
        self.relayout()

    def relayout(self) -> None:
        h, names = self.health, self._names
        if h is None:
            return
        if self.shape == "network":
            self._pos = shapes.network(names, h.links)
        elif self.shape == "sphere":
            self._pos = shapes.sphere(names)
        elif self.shape == "radial":
            self._pos = shapes.radial(names)
        else:
            self._pos = shapes.treemap([(n, h.files[n].loc) for n in names])
        self._spin.stop()
        if self.isVisible():
            self._animate()
        self.update()

    def _animate(self) -> None:
        if self.shape == "sphere" and len(self._names) <= SPIN_NODES:
            self._spin.start(40)

    def showEvent(self, event):
        self._animate()
        super().showEvent(event)

    def hideEvent(self, event):
        self._spin.stop()                       # aucune animation quand l'onglet n'est pas affiché
        super().hideEvent(event)

    def _turn(self) -> None:
        if not self.hovered:
            self.angle += 0.006
            self.update()

    # ── géométrie ────────────────────────────────────────────────────────────
    def _screen(self, x: float, y: float) -> QPointF:
        side = min(self.width(), self.height()) * 0.43 * self.zoom
        wide = self.width() * 0.46 * self.zoom if self.shape in ("network", "treemap") else side
        return QPointF(self.width() / 2 + x * wide, self.height() / 2 + y * side) + self.pan

    def node(self, name: str) -> tuple[QPointF, float, float]:
        """(centre, rayon, profondeur de 0 à 1)."""
        entry = self.health.files[name]
        radius = 4 + min(14, math.sqrt(max(entry.loc, 1)) / 3.2)
        if self.shape == "sphere":
            x, y, z = self._pos[name]
            rx = x * math.cos(self.angle) - z * math.sin(self.angle)
            rz = x * math.sin(self.angle) + z * math.cos(self.angle)
            depth = (rz + 1) / 2
            return self._screen(rx, y), radius * (0.55 + 0.6 * depth), depth
        if self.shape == "treemap":
            x, y, w, h = self._pos[name]
            return self._screen(x + w / 2, y + h / 2), radius, 1.0
        return self._screen(*self._pos[name]), radius, 1.0

    def rect_of(self, name: str) -> QRectF:
        x, y, w, h = self._pos[name]
        return QRectF(self._screen(x, y), self._screen(x + w, y + h)).adjusted(1, 1, -1, -1)

    def at(self, point: QPointF) -> str:
        if self.health is None:
            return ""
        if self.shape == "treemap":
            return next((n for n in self._names if self.rect_of(n).contains(point)), "")
        best, found = 1e9, ""
        for name in self._names:
            centre, radius, _ = self.node(name)
            distance = math.hypot(point.x() - centre.x(), point.y() - centre.y())
            if distance <= radius + 4 and distance < best:
                best, found = distance, name
        return found

    def color_of(self, name: str) -> QColor:
        entry = self.health.files[name]
        if self.by_score:
            return score_color(entry.score, self.theme)
        palette = THEMES[self.theme][3]
        return QColor(palette[sum(entry.lang.encode()) % len(palette)])

    # ── dessin ───────────────────────────────────────────────────────────────
    def paintEvent(self, _event):
        background, link, text = THEMES[self.theme][:3]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(background))
        if self.health is None:
            p.setPen(QColor(text))
            p.drawText(self.rect(), Qt.AlignCenter, "Lancez une analyse pour voir le projet.")
            return
        focus = self.hovered or self.selected
        near = set()
        if focus:
            entry = self.health.files[focus]
            near = {focus, *entry.imports, *entry.used_by}
        needle = self.needle.lower()
        if self.shape == "treemap":
            self._paint_treemap(p, text, near, needle)
            return
        nodes = {n: self.node(n) for n in self._names}
        for a, b in self.health.links:
            if a in nodes and b in nodes:
                hot = focus and focus in (a, b)
                color = QColor(link)
                color.setAlpha(210 if hot else 18 if focus else 55)
                p.setPen(QPen(color, 2.0 if hot else 1.0))
                start, end = nodes[a][0], nodes[b][0]
                middle = (start + end) / 2
                bend = QPointF(-(end.y() - start.y()), end.x() - start.x()) * 0.12
                path = QPainterPath(start)
                path.quadTo(middle + bend, end)
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
        if len(nodes) <= 60:
            named = set(nodes)
        else:                               # au-delà : le fichier visé et ses voisins les plus reliés
            linked = sorted(near, key=lambda n: -len(self.health.files[n].used_by))[:14]
            named = {focus, *linked} if focus else set()
        for name, (centre, radius, depth) in sorted(nodes.items(), key=lambda item: item[1][2]):
            color = self.color_of(name)
            dim = (focus and name not in near) or (needle and needle not in name.lower())
            alpha = 55 if dim else int(120 + 135 * depth)
            halo = QRadialGradient(centre, radius * 3)
            inner = QColor(color)
            inner.setAlpha(alpha // 2)
            outer = QColor(color)
            outer.setAlpha(0)
            halo.setColorAt(0, inner)
            halo.setColorAt(1, outer)
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(centre, radius * 3, radius * 3)
            color.setAlpha(alpha)
            p.setBrush(color)
            p.drawEllipse(centre, radius, radius)
            if name == self.selected:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(text), 2))
                p.drawEllipse(centre, radius + 4, radius + 4)
            if not dim and (name in named or (needle and needle in name.lower())):
                label = QColor(text)
                label.setAlpha(alpha)
                p.setPen(label)
                p.drawText(centre + QPointF(radius + 4, 4), Path(name).name)

    def _paint_treemap(self, p: QPainter, text: str, near: set, needle: str) -> None:
        for name in self._names:
            rect = self.rect_of(name)
            color = self.color_of(name)
            dim = (near and name not in near) or (needle and needle not in name.lower())
            fill = QColor(color)
            fill.setAlpha(20 if dim else 70)
            color.setAlpha(80 if dim else 255)
            p.setBrush(fill)
            p.setPen(QPen(color, 3 if name == self.selected else 1))
            p.drawRoundedRect(rect, 4, 4)
            if rect.width() > 48 and rect.height() > 18:
                p.setPen(QColor(text))
                p.drawText(rect.adjusted(5, 3, -4, -2), Qt.TextSingleLine,
                           p.fontMetrics().elidedText(Path(name).name, Qt.ElideRight, int(rect.width() - 9)))

    # ── souris ───────────────────────────────────────────────────────────────
    def mousePressEvent(self, event):
        self._press = self._last = event.position()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self._last is not None:
            delta = event.position() - self._last
            self._last = event.position()
            if self.shape == "sphere":
                self.angle += delta.x() * 0.008
            else:
                self.pan += delta
        else:
            hovered = self.at(event.position())
            if hovered != self.hovered:
                self.hovered = hovered
                self.setToolTip(f"{hovered} — {self.health.files[hovered].score}/100" if hovered else "")
        self.update()

    def mouseReleaseEvent(self, event):
        if self._press is not None and (event.position() - self._press).manhattanLength() < 5:
            name = self.at(event.position())
            if name:
                self.select(name)
        self._press = self._last = None

    def select(self, name: str) -> None:
        self.selected = name
        self.picked.emit(name)
        self.update()

    def wheelEvent(self, event):
        self.zoom = max(0.3, min(6.0, self.zoom * (1.15 if event.angleDelta().y() > 0 else 0.87)))
        self.update()

    def leaveEvent(self, _event):
        self.hovered = ""
        self.update()


class ScoreRing(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(112, 112)
        self.score, self.grade, self.theme = None, "—", "Néon cyan"

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(10, 10, 92, 92)
        p.setPen(QPen(QColor(128, 128, 128, 60), 9))
        p.drawEllipse(rect)
        color = score_color(self.score or 0, self.theme)
        if self.score is not None:
            p.setPen(QPen(color, 9, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(rect, 90 * 16, -int(360 * 16 * self.score / 100))
        font = QFont(self.font())
        font.setPixelSize(30)
        font.setBold(True)
        p.setFont(font)
        p.setPen(color if self.score is not None else self.palette().text().color())
        p.drawText(rect.adjusted(0, -8, 0, -8), Qt.AlignCenter, "—" if self.score is None else str(self.score))
        font.setPixelSize(12)
        p.setFont(font)
        p.drawText(rect.adjusted(0, 36, 0, 36), Qt.AlignCenter, f"note {self.grade}")


SEVERITY = {"error": "Grave", "warn": "À corriger", "info": "Conseil"}


class Dashboard(QWidget):
    def __init__(self):
        super().__init__()
        self.health: health_mod.Health | None = None
        self.issues: list = []
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.theme_box, self.shape_box, self.color_box = QComboBox(), QComboBox(), QComboBox()
        self.theme_box.addItems(list(THEMES))
        for key, label in shapes.SHAPES.items():
            self.shape_box.addItem(label, key)
        self.color_box.addItem("Couleur : score", True)
        self.color_box.addItem("Couleur : langage", False)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Chercher un fichier…")
        for widget in (self.shape_box, self.theme_box, self.color_box):
            bar.addWidget(widget)
        bar.addWidget(self.find, 1)
        root.addLayout(bar)

        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        self.ring = ScoreRing()
        self.parts = QLabel("")
        self.parts.setWordWrap(True)
        self.files = QListWidget()
        column.addWidget(self.ring, 0, Qt.AlignHCenter)
        column.addWidget(self.parts)
        column.addWidget(QLabel("Fichiers, du plus fragile au plus sain"))
        column.addWidget(self.files, 1)
        self.graph = NeonGraph()
        right = QWidget()
        side = QVBoxLayout(right)
        side.setContentsMargins(0, 0, 0, 0)
        self.card = QTextBrowser()
        self.btn_rescan = QPushButton("Réanalyser ce fichier")
        self.btn_rescan.setEnabled(False)
        side.addWidget(self.card, 1)
        side.addWidget(self.btn_rescan)
        split = QSplitter(Qt.Horizontal)
        for widget in (left, self.graph, right):
            split.addWidget(widget)
        split.setStretchFactor(1, 1)
        split.setSizes([220, 620, 300])
        root.addWidget(split, 1)

        self.theme_box.currentTextChanged.connect(self._restyle)
        self.shape_box.currentIndexChanged.connect(self._reshape)
        self.color_box.currentIndexChanged.connect(self._restyle)
        self.find.textChanged.connect(self._search)
        self.files.currentItemChanged.connect(lambda item, _=None: item and self.graph.select(item.data(Qt.UserRole)))
        self.graph.picked.connect(self.show_file)
        self.btn_rescan.clicked.connect(self.rescan)

    def set_analysis(self, analysis, health: health_mod.Health | None = None) -> None:
        self.health = health or health_mod.assess(analysis)
        self.issues = analysis.issues
        self.graph.set_data(self.health)
        self.card.setHtml("<p>Cliquez un fichier dans le graphe ou la liste.</p>"
                          "<p><i>Les failles signalées sont des motifs à vérifier, pas des preuves.</i></p>")
        self.btn_rescan.setEnabled(False)
        self._fill()

    def _fill(self) -> None:
        h = self.health
        self.ring.score, self.ring.grade = h.score, h.grade
        self.ring.update()
        hidden = max(0, len(h.files) - MAX_NODES)
        self.parts.setText(" · ".join(f"{name} {value}" for name, value in h.parts.items())
                           + (f"\nGraphe : {MAX_NODES} fichiers affichés, {hidden} de plus dans la liste." if hidden else ""))
        self.files.blockSignals(True)
        self.files.clear()
        for entry in sorted(h.files.values(), key=lambda f: (f.score, f.path)):
            item = QListWidgetItem(f"{entry.score:3d}  {entry.path}")
            item.setData(Qt.UserRole, entry.path)
            item.setForeground(score_color(entry.score, self.graph.theme))
            self.files.addItem(item)
        self.files.blockSignals(False)
        self._search(self.find.text())

    def _restyle(self, *_) -> None:
        self.graph.theme = self.ring.theme = self.theme_box.currentText()
        self.graph.by_score = bool(self.color_box.currentData())
        self.graph.update()
        self.ring.update()
        if self.health:
            self._fill()

    def _reshape(self, *_) -> None:
        self.graph.shape = self.shape_box.currentData()
        self.graph.zoom, self.graph.pan = 1.0, QPointF(0, 0)
        self.graph.relayout()

    def _search(self, text: str) -> None:
        self.graph.needle = text
        self.graph.update()
        for row in range(self.files.count()):
            item = self.files.item(row)
            item.setHidden(text.lower() not in item.data(Qt.UserRole).lower())

    def show_file(self, path: str) -> None:
        h = self.health
        entry = h.files[path]
        radius = h.blast_radius(path)
        share = round(100 * len(radius) / max(1, len(h.files) - 1))
        order = {"error": 0, "warn": 1, "info": 2}
        issues = "".join(
            f"<p><b style='color:{score_color({'error': 0, 'warn': 50, 'info': 100}.get(i.severity, 100), self.graph.theme).name()}'>"
            f"{SEVERITY.get(i.severity, i.severity)}</b> · ligne {i.line}<br><b>{escape(i.title)}</b><br>{escape(i.explain)}"
            f"<br><i>Correction : {escape(i.hint) or 'à examiner'}</i></p>"
            for i in sorted(entry.issues, key=lambda i: (order.get(i.severity, 3), i.line))[:60])

        def names(paths):
            more = f"<br>… et {len(paths) - 12} autre(s)" if len(paths) > 12 else ""
            return "<br>".join(escape(p) for p in paths[:12]) + more if paths else "—"

        self.card.setHtml(
            f"<h3>{escape(Path(path).name)}</h3><p>{escape(path)}<br>{escape(entry.lang)} · {entry.loc} lignes</p>"
            f"<h2 style='color:{score_color(entry.score, self.graph.theme).name()}'>{entry.score}/100</h2>"
            f"<p><b>Rayon d'impact :</b> {len(radius)} fichier(s), {share} % du projet<br>{names(radius)}</p>"
            f"<p><b>Utilise :</b><br>{names(entry.imports)}</p><p><b>Utilisé par :</b><br>{names(entry.used_by)}</p>"
            f"<hr>{issues or '<p>Aucune remarque sur ce fichier.</p>'}")
        self.btn_rescan.setEnabled(True)
        for row in range(self.files.count()):
            if self.files.item(row).data(Qt.UserRole) == path:
                self.files.blockSignals(True)
                self.files.setCurrentRow(row)
                self.files.blockSignals(False)
                break

    def rescan(self) -> None:
        path = self.graph.selected
        if not self.health or path not in self.health.files:
            return
        self.health = health_mod.rescan(self.health, self.issues, path)
        self.graph.health = self.health
        self._fill()
        self.show_file(path)
        self.graph.update()
