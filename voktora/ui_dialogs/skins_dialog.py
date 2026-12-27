"""Voktora — ui_dialogs.skins_dialog : choisir un skin, retoucher chaque partie, enregistrer, importer, exporter."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import skins
import theme_manager
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)


class SkinsDialog(QDialog):
    def __init__(self, on_applied: Callable[[], None], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Voktora skins")
        self.resize(720, 460)
        self._on_applied = on_applied
        self._colors: dict[str, str] = {}

        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._show)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.PlainText)
        self.layout_box = self._combo(skins.LAYOUTS.items())
        self.sidebar_box = self._combo(skins.SIDEBARS.items())
        self.theme_box = self._combo((k, k) for k in theme_manager.get_available_themes())

        self.style_box = self._combo(skins.STYLES.items())
        self.icons_box = self._combo(skins.ICON_PACKS.items())
        self.tint_box = self._combo(skins.ICON_TINTS.items())

        form = QFormLayout()
        form.addRow("Disposition", self.layout_box)
        form.addRow("Barre latérale", self.sidebar_box)
        form.addRow("Thème", self.theme_box)
        form.addRow("Style", self.style_box)
        form.addRow("Icônes", self.icons_box)
        form.addRow("Teinte des icônes", self.tint_box)
        self.color_buttons = {}
        for key, label in skins.COLOR_KEYS.items():
            button = QPushButton()
            button.clicked.connect(lambda _=False, k=key: self._pick(k))
            self.color_buttons[key] = button
            form.addRow(label, button)

        self.spotlight_box = QCheckBox("Faire ressortir fortement le meilleur résultat de recherche")
        form.addRow("Recherche", self.spotlight_box)

        right = QVBoxLayout()
        right.addWidget(self.description)
        right.addLayout(form)
        right.addStretch()
        top = QHBoxLayout()
        top.addWidget(self.list, 1)
        top.addLayout(right, 2)

        buttons = QHBoxLayout()
        for label, slot in (("Catalogue en ligne…", self._catalog), ("Importer…", self._import), ("Exporter…", self._export),
                            ("Enregistrer comme…", self._save_as), ("Supprimer", self._delete)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            buttons.addWidget(button)
            if slot == self._delete:
                self.delete_button = button
        buttons.addStretch()
        apply = QPushButton("Appliquer")
        apply.setDefault(True)
        apply.clicked.connect(self.apply)
        buttons.addWidget(apply)

        root = QVBoxLayout(self)
        root.addLayout(top, 1)
        root.addLayout(buttons)
        self._reload(skins.current()["id"])

    @staticmethod
    def _combo(items) -> QComboBox:
        box = QComboBox()
        for key, label in items:
            box.addItem(label, key)
        return box

    def _reload(self, select: str) -> None:
        self.list.clear()
        for ident, skin in skins.all_skins().items():
            item = QListWidgetItem(skin["name"])
            item.setData(Qt.UserRole, ident)
            self.list.addItem(item)
            if ident == select:
                self.list.setCurrentItem(item)

    def _selected(self) -> str:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else skins.DEFAULT_SKIN

    def _show(self, *_) -> None:
        current = skins.current()
        skin = current if current["id"] == self._selected() else skins.all_skins()[self._selected()]
        self.description.setText(skin["description"])
        for box, value in ((self.layout_box, skin["layout"]), (self.sidebar_box, skin["sidebar"]),
                           (self.theme_box, skin["theme"]), (self.style_box, skin["style"]),
                           (self.icons_box, skin["icons"]), (self.tint_box, skin["tint"])):
            box.setCurrentIndex(max(0, box.findData(value)))
        self._colors = dict(skin["colors"])
        self.spotlight_box.setChecked(skin["spotlight"])
        self._paint()
        self.delete_button.setEnabled(skin["id"] not in skins.BUILTIN)

    def _paint(self) -> None:
        for key, button in self.color_buttons.items():
            value = self._colors.get(key)
            button.setText(value or "Couleur du thème")
            swatch = QPixmap(16, 16)
            swatch.fill(QColor(value) if value else Qt.transparent)
            button.setIcon(QIcon(swatch))                      # pastille : une bordure épaisse se dessinait mal

    def _pick(self, key: str) -> None:
        color = QColorDialog.getColor(QColor(self._colors.get(key, "#7c9cf5")), self)
        if color.isValid():
            self._colors[key] = color.name()
            self._paint()

    def _parts(self) -> dict:
        return {"layout": self.layout_box.currentData(), "sidebar": self.sidebar_box.currentData(),
                "theme": self.theme_box.currentData(), "style": self.style_box.currentData(),
                "icons": self.icons_box.currentData(), "tint": self.tint_box.currentData(), "colors": dict(self._colors), "spotlight": self.spotlight_box.isChecked()}

    def apply(self) -> None:
        skins.apply(self._selected(), self._parts())
        self._on_applied()

    def _catalog(self) -> None:
        from ui_main.task_dialog import OUTCOME_OK, run_with_progress
        done = run_with_progress(self, "Catalogue de skins", lambda _ctx: skins.fetch_catalog())
        if done.outcome != OUTCOME_OK:
            if done.error:
                QMessageBox.warning(self, "Skins", done.error)
            return
        choices = {f"{s['name']} — {s['description']}": s for s in done.result}
        if not choices:
            QMessageBox.information(self, "Skins", "Le catalogue est vide.")
            return
        label, ok = QInputDialog.getItem(self, "Catalogue de skins", "Skin à installer :", list(choices), 0, False)
        if ok:
            self._try(lambda: self._reload(skins.save(choices[label])["id"]))

    def _save_as(self) -> None:
        name, ok = QInputDialog.getText(self, "Enregistrer le skin", "Nom du skin :")
        ident = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
        if ok and name.strip():
            self._try(lambda: self._reload(skins.save(
                {"id": ident, "name": name.strip()[:60], "description": "Skin personnel.", **self._parts()})["id"]))

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importer un skin", "", "Skin Voktora (*.json)")
        if path:
            self._try(lambda: self._reload(skins.save(skins.load_file(Path(path)))["id"]))

    def _export(self) -> None:
        skin = {**skins.all_skins()[self._selected()], **self._parts()}
        path, _ = QFileDialog.getSaveFileName(self, "Exporter le skin", f"{skin['id']}.json", "Skin Voktora (*.json)")
        if path:
            self._try(lambda: Path(path).write_text(json.dumps(skin, ensure_ascii=False, indent=2), encoding="utf-8"))

    def _delete(self) -> None:
        skins.delete(self._selected())
        self._reload(skins.DEFAULT_SKIN)

    def _try(self, action: Callable[[], object]) -> None:
        try:
            action()
        except (skins.SkinError, OSError) as exc:
            QMessageBox.warning(self, "Skin", str(exc))
