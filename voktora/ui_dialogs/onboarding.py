"""
Voktora — ui_dialogs.onboarding
Premier lancement : bienvenue, mot de passe maître, apparence, dossier des projets. La visite guidée suit (ui_main.tour).
"""

from __future__ import annotations

from pathlib import Path

import core
import skins
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

MIN_PASSWORD = 8
STEPS = ("Bienvenue", "Sécurité", "Apparence", "Vos projets")


def password_problem(first: str, second: str) -> str:
    if len(first) < MIN_PASSWORD:
        return f"Le mot de passe doit faire au moins {MIN_PASSWORD} caractères."
    return "" if first == second else "Les deux mots de passe sont différents."


def strength(text: str) -> tuple[str, str]:
    if len(text) < MIN_PASSWORD:
        return "Trop court", "#e2556b"
    score = len(text) // 8 + sum(any(map(test, text)) for test in (str.isupper, str.isdigit)) + any(
        not c.isalnum() for c in text)
    return ("Correct", "#c98a12") if score < 3 else ("Solide", "#2fa968")


class OnboardingDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Bienvenue dans Voktora")
        self.resize(640, 500)
        self._password = ""
        self.folder = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        self.progress = QLabel()
        root.addWidget(self.progress)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        for build in (self._welcome, self._security, self._look, self._projects):
            self.pages.addWidget(build())
        self.error = QLabel()
        self.error.setStyleSheet("color:#e2556b;")
        root.addWidget(self.error)
        row = QHBoxLayout()
        self.back = QPushButton("Retour")
        self.next = QPushButton("Continuer")
        self.next.setObjectName("primary")
        self.next.setDefault(True)
        self.back.clicked.connect(lambda: self._go(self.pages.currentIndex() - 1))
        self.next.clicked.connect(self.advance)
        row.addWidget(self.back)
        row.addStretch()
        row.addWidget(self.next)
        root.addLayout(row)
        self._go(0)

    # ── pages ────────────────────────────────────────────────────────────────
    def _page(self, title: str, text: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        heading = QLabel(title)
        heading.setStyleSheet("font-size: 26px; font-weight: 700;")
        body = QLabel(text)
        body.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(body)
        return page, layout

    def _welcome(self) -> QWidget:
        page, layout = self._page("Bienvenue 👋", "Voktora rassemble vos projets : les retrouver, les ouvrir, les "
                                  "sauvegarder, les analyser. Trois réglages rapides, puis une visite guidée.")
        for color, line in (("#4f8ef7", "Tous vos projets au même endroit"), ("#2fa968", "Git, snapshots et time machine"),
                            ("#d0579f", "Des skins et des plugins pour le rendre à votre goût")):
            label = QLabel(f"<span style='color:{color}; font-size:18px'>●</span>  {line}")
            layout.addWidget(label)
        layout.addStretch()
        return page

    def _security(self) -> QWidget:
        page, layout = self._page("Protégez vos secrets", "Le mot de passe maître chiffre vos jetons et clés. Il n'est "
                                  "jamais enregistré : s'il est perdu, les secrets ne sont pas récupérables.")
        self.first, self.second = QLineEdit(), QLineEdit()
        for field, hint in ((self.first, "Mot de passe maître"), (self.second, "Confirmation")):
            field.setEchoMode(QLineEdit.Password)
            field.setPlaceholderText(hint)
            layout.addWidget(field)
        self.meter = QLabel()
        layout.addWidget(self.meter)
        self.first.textChanged.connect(self._measure)
        self.skip = QCheckBox("Continuer sans protéger les secrets (déconseillé)")
        layout.addWidget(self.skip)
        layout.addStretch()
        return page

    def _measure(self, text: str) -> None:
        label, color = strength(text)
        self.meter.setText(f"<span style='color:{color}'>● {label}</span>" if text else "")

    def _look(self) -> QWidget:
        page, layout = self._page("Choisissez une apparence", "Tout se change plus tard dans « Skins ».")
        grid = QGridLayout()
        self.skin_group = QButtonGroup(page)
        for index, (ident, skin) in enumerate(skins.BUILTIN.items()):
            button = QPushButton(f"{skin['name']}\n{skins.LAYOUTS[skin['layout']]}")
            button.setCheckable(True)
            button.setMinimumHeight(56)
            button.setProperty("skin", ident)
            button.setToolTip(skin["description"])
            button.setChecked(ident == skins.DEFAULT_SKIN)
            self.skin_group.addButton(button)
            grid.addWidget(button, index // 3, index % 3)
        layout.addLayout(grid)
        self.light = QCheckBox("Thème clair")
        layout.addWidget(self.light)
        layout.addStretch()
        return page

    def _projects(self) -> QWidget:
        page, layout = self._page("Où sont vos projets ?", "Le dossier proposé pour créer et cloner. Vos projets "
                                  "existants s'importent ensuite avec « Importer ».")
        row = QHBoxLayout()
        self.folder_label = QLineEdit()
        self.folder_label.setReadOnly(True)
        self.folder_label.setPlaceholderText("Aucun dossier choisi (facultatif)")
        choose = QPushButton("Choisir…")
        choose.clicked.connect(self._choose)
        row.addWidget(self.folder_label, 1)
        row.addWidget(choose)
        layout.addLayout(row)
        layout.addStretch()
        return page

    def _choose(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Dossier des projets", str(Path.home()))
        if folder:
            self.folder = folder
            self.folder_label.setText(folder)

    # ── déroulement ──────────────────────────────────────────────────────────
    def _go(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.error.clear()
        self.progress.setText("   ".join(f"<b style='color:#4f8ef7'>● {n}</b>" if i == index else f"○ {n}"
                                         for i, n in enumerate(STEPS)))
        self.progress.setTextFormat(Qt.RichText)
        self.back.setVisible(index > 0)
        self.next.setText("Démarrer" if index == len(STEPS) - 1 else "Continuer")

    def advance(self) -> None:
        index = self.pages.currentIndex()
        if index == 1:
            problem = "" if self.skip.isChecked() else password_problem(self.first.text(), self.second.text())
            if problem:
                self.error.setText(problem)
                return
            self._password = "" if self.skip.isChecked() else self.first.text()
        if index == len(STEPS) - 1:
            self.accept()
        else:
            self._go(index + 1)

    def get_password(self) -> str:
        return self._password

    def apply_choices(self) -> None:
        """Après la création du coffre : skin, thème et dossier ; la visite guidée reste à faire."""
        chosen = self.skin_group.checkedButton()
        skins.apply(chosen.property("skin") if chosen else skins.DEFAULT_SKIN,
                    {"theme": "sobre-clair", "colors": {}} if self.light.isChecked() else None)
        if self.folder:
            core.set_storage_config(self.folder)
        core.set_app_config({**core.get_app_config(), "tour_pending": True, "sobre_applied": True})
