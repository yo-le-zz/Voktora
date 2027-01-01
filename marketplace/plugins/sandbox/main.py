"""Sandbox : un onglet par projet pour choisir le niveau d'isolement et lancer une commande."""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import engine

TIMEOUT = 600


class Panel(QWidget):
    def __init__(self, api):
        super().__init__()
        self.api, self.project = api, None
        root = QVBoxLayout(self)
        form = QFormLayout()
        self.level, self.files = QComboBox(), QComboBox()
        for box, choices in ((self.level, engine.LEVELS), (self.files, engine.FILES)):
            for key, label in choices.items():
                box.addItem(label, key)
        self.command = QLineEdit()
        self.image = QLineEdit()
        self.network = QCheckBox("Autoriser le réseau")
        self.memory = QSpinBox()
        self.memory.setRange(64, 65536)
        self.memory.setSuffix(" Mo")
        self.cpus = QDoubleSpinBox()
        self.cpus.setRange(0.25, 64)
        self.env = QPlainTextEdit()
        self.env.setPlaceholderText("NOM=valeur (une par ligne)")
        self.env.setMaximumHeight(70)
        for label, widget in (("Isolement", self.level), ("Fichiers", self.files), ("Commande", self.command),
                              ("Image Docker", self.image), ("Réseau", self.network), ("Mémoire", self.memory),
                              ("Processeurs", self.cpus), ("Variables", self.env)):
            form.addRow(label, widget)
        root.addLayout(form)
        self.info = QLabel()
        self.info.setWordWrap(True)
        root.addWidget(self.info)
        self.run = QPushButton("Lancer dans la sandbox")
        self.run.clicked.connect(self.launch)
        root.addWidget(self.run)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        root.addWidget(self.output, 1)
        for signal in (self.level.currentIndexChanged, self.files.currentIndexChanged, self.network.toggled):
            signal.connect(self.refresh_info)
        self._show(engine.Profile())

    def _show(self, profile) -> None:
        self.level.setCurrentIndex(max(0, self.level.findData(profile.level)))
        self.files.setCurrentIndex(max(0, self.files.findData(profile.files)))
        self.command.setText(profile.command)
        self.image.setText(profile.image)
        self.network.setChecked(profile.network)
        self.memory.setValue(profile.memory_mb)
        self.cpus.setValue(profile.cpus)
        self.env.setPlainText("\n".join(f"{k}={v}" for k, v in profile.env.items()))
        self.refresh_info()

    def profile(self):
        return engine.Profile(self.level.currentData(), self.command.text(), self.image.text(), self.files.currentData(),
                              self.network.isChecked(), self.memory.value(), self.cpus.value(),
                              engine.parse_env(self.env.toPlainText()))

    def refresh_info(self, *_) -> None:
        level = self.level.currentData()
        reason = engine.available(level)
        draft = engine.Profile(level=level, files=self.files.currentData(), network=self.network.isChecked())
        self.info.setText(" ".join([reason] if reason else engine.notes(draft)) or "Isolement prêt.")
        self.image.setEnabled(level == "docker")
        self.run.setEnabled(not reason and self.project is not None)

    def saved(self) -> dict:
        """Réglages par projet, dans le dossier privé du plugin."""
        try:
            data = json.loads(self.api.read_text("profiles.json", "{}") or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def set_project(self, path) -> None:
        self.project = Path(path) if path else None
        self._show(engine.Profile.load(self.saved().get(str(self.project))))
        self.output.clear()

    def execute(self, profile, project: Path) -> str:
        """Hors du fil graphique."""
        with tempfile.TemporaryDirectory(prefix="voktora-sandbox-", ignore_cleanup_errors=True) as temporary:
            target = project
            # wasmtime ne sait pas monter en lecture seule : « lecture seule » veut alors dire « sur une copie »
            if profile.files == "copy" or (profile.level == "wasm" and profile.files == "ro"):
                target = Path(temporary) / project.name
                shutil.copytree(project, target, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules"))
            name = f"voktora-sandbox-{uuid.uuid4().hex[:10]}"
            try:
                code, out = self.api.run(engine.command(profile, target, name), cwd=target, timeout=TIMEOUT)
            finally:
                if profile.level == "docker":                  # délai dépassé : le conteneur ne doit pas survivre
                    try:
                        self.api.run(["docker", "rm", "-f", name], timeout=30)
                    except Exception:                          # noqa: BLE001 - déjà supprimé
                        pass
        return f"{out.rstrip()}\n\n— code de sortie : {code}"

    def launch(self) -> None:
        if self.project is None:
            return
        try:
            profile = self.profile()
            engine.command(profile, self.project)              # refus immédiat d'un réglage invalide
        except engine.SandboxError as exc:
            self.output.setPlainText(str(exc))
            return
        saved = {**self.saved(), str(self.project): profile.dump()}
        self.api.write_text("profiles.json", json.dumps(saved, ensure_ascii=False, indent=2))
        self.run.setEnabled(False)
        self.output.setPlainText("Exécution…")
        project = self.project

        def done(text):
            self.output.setPlainText(text[-200_000:])
            self.refresh_info()

        def failed(exc):
            self.output.setPlainText(str(exc))
            self.refresh_info()

        self.api.run_async(lambda: self.execute(profile, project), done, failed)


def on_load(api) -> None:
    api.add_project_tab("Sandbox", lambda _ctx: Panel(api), icon="mdi:cube-outline")
