"""Premier lancement et visite guidée."""

from __future__ import annotations

import core
import pytest
import skins
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from ui_dialogs.onboarding import OnboardingDialog, password_problem, strength


@pytest.fixture(autouse=True)
def restore():
    saved, storage = core.get_app_config(), core.get_storage_config()
    yield
    core.set_app_config(saved)
    core.set_storage_config(storage.get("projects_root"))


def test_password_rules():
    assert password_problem("court", "court") and password_problem("assez-long", "autre-chose")
    assert not password_problem("assez-long", "assez-long")
    assert strength("abc")[0] == "Trop court" and strength("Un-Tres-Long-Mot-2026")[0] == "Solide"


def test_wizard_blocks_bad_passwords_and_applies_choices(tmp_path):
    QApplication.instance() or QApplication([])
    wizard = OnboardingDialog()
    wizard.advance()
    wizard.advance()                                          # mot de passe vide : on reste là
    assert wizard.pages.currentIndex() == 1 and wizard.error.text()
    wizard.first.setText("mot-de-passe")
    wizard.second.setText("mot-de-passe")
    wizard.advance()
    wizard.light.setChecked(True)
    next(b for b in wizard.skin_group.buttons() if b.property("skin") == "cockpit").setChecked(True)
    wizard.advance()
    wizard.folder = str(tmp_path)
    wizard.advance()
    assert wizard.result() == 1 and wizard.get_password() == "mot-de-passe"
    wizard.apply_choices()
    assert skins.current()["id"] == "cockpit" and skins.current()["theme"] == "sobre-clair"
    assert core.get_storage_config()["projects_root"] == str(tmp_path) and core.get_app_config()["tour_pending"]


def test_skipping_the_password_is_explicit():
    QApplication.instance() or QApplication([])
    wizard = OnboardingDialog()
    wizard.advance()
    wizard.skip.setChecked(True)
    wizard.advance()
    assert wizard.pages.currentIndex() == 2 and wizard.get_password() == ""


def test_tour_walks_through_the_window():
    from ui_main.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.resize(1200, 700)
        window.show()
        core.set_app_config({**core.get_app_config(), "tour_pending": True})
        window.start_tour()
        app.processEvents()
        tour = window._tour
        assert not core.get_app_config()["tour_pending"] and not tour.hole().isNull()
        assert not tour.grab().isNull()
        for _ in range(3):
            tour.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.NoModifier))
        assert tour.index == 3 and tour.bubble.geometry().right() <= window.width()
        done = []
        tour.finished.connect(lambda: done.append(True))
        for _ in range(3):
            tour.next.click()
        assert done
    finally:
        window.close()
        window.deleteLater()
