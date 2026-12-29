"""Mon bilan : commits, langages, heures et projets d'une période. Tout reste sur la machine."""

from __future__ import annotations

import datetime as dt
from html import escape
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import stats

COLORS = ("#4f8ef7", "#2fa968", "#e8703a", "#9b6ee8", "#d0579f", "#14a8a0", "#c98a12", "#e2556b")
MAX_PROJECTS = 400


class Bars(QWidget):
    """Barres horizontales colorées : [(libellé, valeur)]."""

    def __init__(self):
        super().__init__()
        self.rows: list[tuple[str, int]] = []

    def set_rows(self, rows) -> None:
        self.rows = list(rows)
        self.setMinimumHeight(max(30, 24 * len(self.rows)))
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top = max((v for _, v in self.rows), default=0) or 1
        for i, (label, value) in enumerate(self.rows):
            y = i * 24
            p.setPen(self.palette().text().color())
            p.drawText(QRectF(0, y, 120, 22), Qt.AlignVCenter, p.fontMetrics().elidedText(label, Qt.ElideRight, 116))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(COLORS[i % len(COLORS)]))
            width = max(3.0, (self.width() - 200) * value / top)
            p.drawRoundedRect(QRectF(124, y + 4, width, 14), 5, 5)
            p.setPen(self.palette().text().color())
            p.drawText(QRectF(130 + width, y, 70, 22), Qt.AlignVCenter, str(value))


class Columns(QWidget):
    """Histogramme compact (heures, jours)."""

    def __init__(self, labels, color: str):
        super().__init__()
        self.labels, self.color, self.values = labels, color, [0] * len(labels)
        self.setMinimumHeight(110)

    def set_values(self, values) -> None:
        self.values = list(values)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top = max(self.values) or 1
        step = self.width() / len(self.values)
        for i, value in enumerate(self.values):
            height = (self.height() - 22) * value / top
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self.color))
            p.drawRoundedRect(QRectF(i * step + 2, self.height() - 18 - height, step - 4, height), 3, 3)
            p.setPen(self.palette().text().color())
            p.drawText(QRectF(i * step, self.height() - 16, step, 16), Qt.AlignCenter, self.labels[i])


def _card(title: str, color: str, body: QWidget) -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    frame.setStyleSheet(f"QFrame#card {{ border: 1px solid {color}; border-radius: 12px; }} QLabel {{ border: none; }}")
    layout = QVBoxLayout(frame)
    head = QLabel(title)
    head.setStyleSheet(f"color: {color}; font-weight: 700;")
    layout.addWidget(head)
    layout.addWidget(body)
    return frame


class Recap(QDialog):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api, self.summary, self._run = api, None, 0
        self.setWindowTitle("Mon bilan")
        self.resize(860, 700)
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.period = QComboBox()
        for key, label in stats.PERIODS.items():
            self.period.addItem(label, key)
        self.status = QLabel("")
        self.copy = QPushButton("Copier")
        self.copy.setEnabled(False)
        bar.addWidget(self.period)
        bar.addWidget(self.status, 1)
        bar.addWidget(self.copy)
        root.addLayout(bar)

        page = QWidget()
        grid = QGridLayout(page)
        grid.setSpacing(12)
        self.numbers = {}
        for i, (key, title) in enumerate((("commits", "Commits"), ("added", "Lignes ajoutées"),
                                          ("removed", "Lignes retirées"), ("projects", "Projets"),
                                          ("active_days", "Jours actifs"), ("streak", "Meilleure série"))):
            value = QLabel("—")
            value.setStyleSheet(f"color: {COLORS[i]}; font-size: 28px; font-weight: 800;")
            self.numbers[key] = value
            grid.addWidget(_card(title, COLORS[i], value), i // 3, i % 3)
        self.profile = QLabel("")
        self.profile.setWordWrap(True)
        grid.addWidget(_card("Votre profil (pour s'amuser)", "#d0579f", self.profile), 2, 0, 1, 3)
        self.languages, self.top = Bars(), Bars()
        self.hours = Columns([str(h) if h % 3 == 0 else "" for h in range(24)], "#9b6ee8")
        self.weekdays = Columns([d[:3] for d in stats.DAYS], "#14a8a0")
        grid.addWidget(_card("Langages (lignes modifiées)", "#4f8ef7", self.languages), 3, 0, 1, 3)
        grid.addWidget(_card("Projets les plus actifs (commits)", "#2fa968", self.top), 4, 0, 1, 3)
        grid.addWidget(_card("Heures", "#9b6ee8", self.hours), 5, 0, 1, 2)
        grid.addWidget(_card("Jours", "#14a8a0", self.weekdays), 5, 2)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(page)
        root.addWidget(scroll, 1)
        self.period.currentIndexChanged.connect(self.refresh)
        self.copy.clicked.connect(self._copy)

    def collect(self, period: str, paths: list[tuple[str, str]]) -> tuple[dict, int]:
        """Lecture des dépôts (hors du fil graphique). Retourne (bilan, dépôts lus)."""
        today, found, emails = dt.date.today(), {}, set()
        for _name, path in paths[:MAX_PROJECTS]:
            if not (Path(path) / ".git").exists():
                continue
            code, out = self.api.run(["git", "config", "user.email"], cwd=path, timeout=10)
            if code == 0 and out.strip():
                emails.add(out.strip().lower())
        for name, path in paths[:MAX_PROJECTS]:
            if not (Path(path) / ".git").exists():
                continue
            code, out = self.api.run(stats.log_command(period, today), cwd=path, timeout=60)
            if code == 0:
                label = name if name not in found else f"{name} ({Path(path).parent.name})"
                found[label] = stats.parse(out, emails)
        return stats.summarize(found), len(found)

    def refresh(self) -> None:
        self._run += 1
        run, period = self._run, self.period.currentData()
        paths = [(p.get("name") or Path(p["path"]).name, p["path"]) for p in self.api.projects()]
        self.status.setText("Lecture des historiques…")
        self.copy.setEnabled(False)

        def done(result):
            if run == self._run:                       # une période choisie entre-temps l'emporte
                self.show_summary(*result)

        self.api.run_async(lambda: self.collect(period, paths), done,
                           lambda exc: self.status.setText(f"Erreur : {exc}"))

    def show_summary(self, summary: dict, repos: int) -> None:
        self.summary = summary
        for key, label in self.numbers.items():
            label.setText(f"{summary[key]:,}".replace(",", " "))
        self.profile.setText("<br>".join(f"<b style='color:{COLORS[i % len(COLORS)]}'>{escape(t)}</b> — {escape(d)}"
                                         for i, (t, d) in enumerate(stats.personality(summary))))
        self.languages.set_rows(summary["languages"])
        self.top.set_rows(summary["top_projects"])
        self.hours.set_values(summary["hours"])
        self.weekdays.set_values(summary["weekdays"])
        self.status.setText(f"{repos} dépôt(s) Git lus.")
        self.copy.setEnabled(True)

    def _copy(self) -> None:
        self.api.set_clipboard_text(stats.markdown(self.period.currentData(), self.summary))
        self.status.setText("Bilan copié (Markdown).")


def on_load(api) -> None:
    def show() -> None:
        dialog = Recap(api)
        dialog.refresh()
        dialog.exec()

    api.add_menu_action("Outils", "Mon bilan…", show, icon="mdi:chart-timeline-variant")
