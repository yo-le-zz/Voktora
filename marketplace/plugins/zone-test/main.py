"""Zone de test : onglet de projet pour créer une copie, comparer, fusionner et jeter."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import zone

COLORS = {"added": "#2fa968", "modified": "#c98a12", "removed": "#e2556b"}


class Panel(QWidget):
    def __init__(self, api):
        super().__init__()
        self.api, self.project = api, None
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        self.zones = QComboBox()
        row.addWidget(self.zones, 1)
        self.buttons = {}
        for key, label, slot in (("new", "Nouvelle zone", self.create), ("open", "Ouvrir le dossier", self.open),
                                 ("refresh", "Comparer", self.compare), ("delete", "Jeter la zone", self.delete)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            self.buttons[key] = button
            row.addWidget(button)
        root.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.files = QListWidget()
        root.addWidget(self.files, 1)
        self.merge_button = QPushButton("Reporter les fichiers cochés dans l'original")
        self.merge_button.clicked.connect(self.merge)
        root.addWidget(self.merge_button)
        self.zones.currentIndexChanged.connect(self.compare)

    def base(self) -> Path:
        return Path(self.api.data_dir) / "zones"

    def current(self) -> Path | None:
        data = self.zones.currentData()
        return Path(data) if data else None

    def set_project(self, path) -> None:
        self.project = Path(path) if path else None
        self.reload()

    def reload(self, select: Path | None = None) -> None:
        self.zones.blockSignals(True)
        self.zones.clear()
        for found in zone.zones(self.project, self.base()) if self.project else []:
            self.zones.addItem(found.name, str(found))
        if select:
            self.zones.setCurrentIndex(max(0, self.zones.findData(str(select))))
        self.zones.blockSignals(False)
        self.compare()

    def compare(self, *_) -> None:
        self.files.clear()
        current = self.current()
        for key in ("open", "refresh", "delete"):
            self.buttons[key].setEnabled(current is not None)
        self.buttons["new"].setEnabled(self.project is not None)
        found = []
        if current:
            try:
                found = zone.changes(current)
            except (zone.ZoneError, OSError) as exc:
                self.status.setText(str(exc))
        for name, state, conflict in found:
            item = QListWidgetItem(f"{zone.STATES[state]} : {name}" + ("  ⚠ l'original a changé aussi" if conflict else ""))
            item.setData(Qt.UserRole, name)
            item.setForeground(QColor(COLORS[state]))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if conflict else Qt.Checked)
            self.files.addItem(item)
        self.merge_button.setEnabled(bool(found))
        if current is None:
            self.status.setText("Créez une zone : une copie où tout essayer sans toucher à l'original.")
        elif not found:
            self.status.setText("Aucune différence avec la copie de départ. Ouvrez le dossier et essayez.")
        else:
            self.status.setText(f"{len(found)} fichier(s) changé(s) dans la zone.")

    def create(self) -> None:
        if self.project:
            try:
                self.reload(zone.create(self.project, self.base()))
            except (zone.ZoneError, OSError) as exc:
                self.status.setText(str(exc))

    def open(self) -> None:
        if current := self.current():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(current)))

    def checked(self) -> list[str]:
        return [self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())
                if self.files.item(i).checkState() == Qt.Checked]

    def merge(self) -> None:
        current, names = self.current(), self.checked()
        if not current or not names or not self.api.confirm(
                "Zone de test", f"Reporter {len(names)} fichier(s) dans « {self.project.name} » ?"):
            return
        try:
            done, refused, backup = zone.merge(current, names, force=True)   # les conflits se cochent à la main
        except (zone.ZoneError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.compare()
        self.status.setText(f"{len(done)} fichier(s) reporté(s), {len(refused)} refusé(s). Anciennes versions : {backup}")

    def delete(self) -> None:
        current = self.current()
        if current and self.api.confirm("Zone de test", f"Jeter la zone « {current.name} » et ses essais ?"):
            zone.delete(current)
            self.reload()


def on_load(api) -> None:
    api.add_project_tab("Zone de test", lambda _ctx: Panel(api), icon="mdi:flask-outline")
