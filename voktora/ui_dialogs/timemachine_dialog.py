"""Voktora — ui_dialogs.timemachine_dialog : revenir à une date, voir les changements, reconstituer."""

from __future__ import annotations

from pathlib import Path

import timemachine
from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)
from ui_main.task_dialog import OUTCOME_OK, run_task

_CHANGE = {"added": ("+", "#7cc096"), "removed": ("−", "#e07c82"), "modified": ("~", "#d9bd7a")}


class TimeMachineDialog(QDialog):
    def __init__(self, project: Path, parent=None):
        super().__init__(parent)
        self.project = Path(project)
        self.setWindowTitle(f"Time machine — {self.project.name}")
        self.resize(760, 560)
        saved = timemachine.settings(self.project)
        root = QVBoxLayout(self)

        self.enabled = QCheckBox("Enregistrer des points automatiquement pour ce projet")
        self.enabled.setChecked(saved["enabled"])
        root.addWidget(self.enabled)
        options = QHBoxLayout()
        self.every = QSpinBox()
        self.every.setRange(5, 1440)
        self.every.setSuffix(" min")
        self.every.setValue(saved["every_min"])
        self.max_mb = QSpinBox()
        self.max_mb.setRange(20, 100_000)
        self.max_mb.setSuffix(" Mo")
        self.max_mb.setValue(saved["max_mb"])
        for label, widget in (("Toutes les", self.every), ("Espace maximal", self.max_mb)):
            options.addWidget(QLabel(label))
            options.addWidget(widget)
        options.addStretch()
        now = QPushButton("Enregistrer un point maintenant")
        now.clicked.connect(self._capture)
        options.addWidget(now)
        root.addLayout(options)
        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        travel = QHBoxLayout()
        travel.addWidget(QLabel("Revenir au"))
        self.moment = QDateTimeEdit(QDateTime.currentDateTime())
        self.moment.setCalendarPopup(True)
        self.moment.setDisplayFormat("dd/MM/yyyy HH:mm")
        travel.addWidget(self.moment)
        travel.addStretch()
        root.addLayout(travel)

        lists = QHBoxLayout()
        self.points = QListWidget()
        self.files = QListWidget()
        lists.addWidget(self.points, 1)
        lists.addWidget(self.files, 1)
        root.addLayout(lists, 1)
        self.build = QPushButton("Reconstituer dans un dossier…")
        self.build.clicked.connect(self._rebuild)
        root.addWidget(self.build, alignment=Qt.AlignRight)

        self.enabled.toggled.connect(self._save)
        self.every.valueChanged.connect(self._save)
        self.max_mb.valueChanged.connect(self._save)
        self.moment.dateTimeChanged.connect(self._travel)
        self.points.currentRowChanged.connect(self._show)
        self.reload()

    def _save(self, *_) -> None:
        timemachine.configure(self.project, enabled=self.enabled.isChecked(), every_min=self.every.value(),
                              max_mb=self.max_mb.value())

    def reload(self) -> None:
        self._points = timemachine.points(self.project)
        self.points.clear()
        for snap in reversed(self._points):
            item = QListWidgetItem(f"{timemachine.when(snap):%d/%m/%Y %H:%M} — {snap.label} ({snap.files} fichiers)")
            item.setData(Qt.UserRole, str(snap.path))
            self.points.addItem(item)
        used = timemachine.used_bytes(self.project) / 1048576
        if self._points:
            first = timemachine.when(self._points[0])
            self.status.setText(f"Historisé depuis le {first:%d/%m/%Y %H:%M} — {used:.1f} Mo utilisés par les points "
                                "automatiques. Rien n'est enregistré quand Voktora est fermé.")
            self.points.setCurrentRow(0)
        else:
            self.status.setText("Ce projet n'est pas historisé : aucun point à reconstituer. Activez l'option ci-dessus "
                                "(le passé d'avant l'activation ne peut pas être retrouvé).")
        self.build.setEnabled(bool(self._points))

    def selected(self):
        item = self.points.currentItem()
        return next((s for s in self._points if item and str(s.path) == item.data(Qt.UserRole)), None)

    def _travel(self, value: QDateTime) -> None:
        snap = timemachine.at(self.project, value.toPython())
        if snap is None:
            self.points.setCurrentRow(-1)
            self.files.clear()
            self.build.setEnabled(False)
            self.status.setText("Le projet n'était pas encore historisé à cette date.")
            return
        for row in range(self.points.count()):
            if self.points.item(row).data(Qt.UserRole) == str(snap.path):
                self.points.setCurrentRow(row)

    def _show(self, _row: int) -> None:
        self.files.clear()
        snap = self.selected()
        self.build.setEnabled(snap is not None)
        if snap is None:
            return
        changed = timemachine.changes(self.project, snap)
        for path, kind in sorted(changed.items()):
            mark, color = _CHANGE.get(kind, ("•", "#9298a3"))
            item = QListWidgetItem(f"{mark} {path}")
            item.setForeground(QColor(color))
            self.files.addItem(item)
        if not changed:
            self.files.addItem("Premier point, ou aucun changement de contenu.")

    def _capture(self) -> None:
        done = run_task(self, "Time machine", lambda ctx: timemachine.capture(self.project, cancel=ctx.is_cancelled))
        if done.outcome != OUTCOME_OK and done.error:
            QMessageBox.warning(self, "Time machine", done.error)
        self.reload()
        if done.outcome == OUTCOME_OK and done.result is None:
            self.status.setText("Rien n'a changé depuis le dernier point.")

    def _rebuild(self) -> None:
        snap = self.selected()
        parent = QFileDialog.getExistingDirectory(self, "Où créer la copie ?", str(self.project.parent))
        if not snap or not parent:
            return
        target = Path(parent) / f"{self.project.name}_{timemachine.when(snap):%Y-%m-%d_%H-%M}"
        try:
            timemachine.rebuild(snap, target)
        except (OSError, FileExistsError, ValueError) as exc:
            QMessageBox.warning(self, "Time machine", str(exc))
            return
        QMessageBox.information(self, "Time machine", f"Copie créée :\n{target}\nL'original n'a pas été modifié.")
