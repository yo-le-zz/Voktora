"""Voktora — ui_dialogs.ci_dialog : « crash test » local de la CI GitHub d'un projet."""

from __future__ import annotations

from pathlib import Path

import ci_local
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)
from ui_main.task_dialog import OUTCOME_ERROR, run_task


class CiDialog(QDialog):
    def __init__(self, project: Path, parent=None, runner=None, available=None):
        super().__init__(parent)
        self.project = Path(project)
        self._runner = runner or ci_local._docker                     # noqa: SLF001 - remplaçable dans les tests
        self.setWindowTitle(f"CI en local — {self.project.name}")
        self.resize(900, 640)
        root = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Tâche / étape", "État"])
        self.tree.setColumnWidth(0, 560)
        root.addWidget(self.tree, 2)
        root.addWidget(QLabel("Problèmes repérés à la lecture"))
        self.problems = QListWidget()
        root.addWidget(self.problems, 1)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Journal d'exécution")
        root.addWidget(self.log, 2)
        row = QHBoxLayout()
        self.network = QCheckBox("Autoriser le réseau dans les conteneurs (installation des dépendances)")
        self.network.setChecked(True)
        row.addWidget(self.network, 1)
        again = QPushButton("Relire les workflows")
        again.clicked.connect(self.reload)
        self.start = QPushButton("Exécuter dans Docker")
        self.start.clicked.connect(self.execute)
        row.addWidget(again)
        row.addWidget(self.start)
        root.addLayout(row)
        self._available = available or ci_local.docker_available
        self.reload()

    def reload(self) -> None:
        self.plan = ci_local.load(self.project)
        self.tree.clear()
        for job in self.plan.jobs:
            top = QTreeWidgetItem([job.title, job.image or "non émulable"])
            for step in job.steps:
                top.addChild(QTreeWidgetItem([step.name, step.note or "à exécuter"]))
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        self.problems.clear()
        self.problems.addItems(self.plan.problems or ["Rien à signaler."])
        reason = self._available()
        runnable = any(j.image for j in self.plan.jobs)
        self.start.setEnabled(not reason and runnable)
        self.status.setText(f"{reason} La lecture et les avertissements restent disponibles." if reason else
                            "Les commandes s'exécutent dans des conteneurs, sur une copie du projet. Ce n'est pas GitHub : "
                            "un succès ici ne garantit pas un succès là-bas.")

    def confirmed(self) -> bool:
        return QMessageBox.question(
            self, "Exécuter la CI", "Les commandes de ces workflows vont s'exécuter dans Docker"
            + (" avec accès au réseau" if self.network.isChecked() else "")
            + ".\nNe lancez que les workflows d'un projet auquel vous faites confiance. Continuer ?") == QMessageBox.Yes

    def execute(self) -> None:
        if not self.confirmed():
            return
        network = self.network.isChecked()
        done = run_task(self, "CI en local", lambda ctx: ci_local.run(
            self.project, self.plan, network, ctx.log, ctx.is_cancelled, self._runner))
        if done.outcome == OUTCOME_ERROR:
            QMessageBox.warning(self, "CI en local", str(done.error))
        if done.result is not None:
            self.show_results(done.result)

    def show_results(self, results: list) -> None:
        for index, result in enumerate(results):
            for row in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(row)
                if item.text(0) == result.job:
                    text, color = ("réussie", "#2fa968") if result.ok else ("non exécutée", "#c98a12") \
                        if result.ok is None else (f"échec : {result.failed_step or 'voir le journal'}", "#e2556b")
                    item.setText(1, text)
                    item.setForeground(1, QColor(color))
                    item.setData(0, Qt.UserRole, index)
        self.log.setPlainText("\n\n".join(r.log for r in results))
        failed = sum(r.ok is False for r in results)
        self.status.setText(f"{sum(r.ok is True for r in results)} réussie(s), {failed} en échec, "
                            f"{sum(r.ok is None for r in results)} non exécutée(s).")
