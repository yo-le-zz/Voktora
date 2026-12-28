"""Habillage selon le thème, barre latérale, page projet et numéro de version à deux chiffres."""

from __future__ import annotations

import core
import self_update
import skins
import theme_manager
import ui_style
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout

LIGHT = theme_manager.load_theme("sobre-clair")["colors"]


def test_retint_is_a_single_pass_and_keeps_unknown_colors():
    colors = {"base": "#2a2d33", "surface0": "#ffffff"}            # une cible égale à une autre source
    assert ui_style.retint("a:#16171A; b:#2a2d33; c:#123456", colors) == "a:#2a2d33; b:#ffffff; c:#123456"


def test_hardcoded_dialog_colors_follow_the_theme_and_back():
    app = QApplication.instance() or QApplication([])
    saved = core.get_app_config()
    dialog = QDialog()
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(0, 0, 0, 0)
    label = QLabel("x")
    label.setStyleSheet("color:#e6e7ea;")
    layout.addWidget(label)
    try:
        skins.apply("sobre", {"theme": "sobre-clair"})
        theme_manager.apply_theme_to_app(app)
        dialog.show()
        app.processEvents()
        assert LIGHT["text"] in label.styleSheet() and layout.contentsMargins().left() == 16
        skins.apply("sobre")
        theme_manager.apply_theme_to_app(app)
        assert "#e6e7ea" in label.styleSheet()
        label.setStyleSheet("color:#7c9cf5;")                      # la fenêtre change son style ensuite
        dialog.hide()
        label.show()
        dialog.show()
        app.processEvents()
        assert "#7c9cf5" in label.styleSheet()
    finally:
        dialog.close()
        core.set_app_config(saved)
        theme_manager.apply_theme_to_app(app)


def test_sidebar_navigation_and_project_page(tmp_path):
    from ui_main.main_window import MainWindow
    QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert list(window._nav) == ["projects", "skins", "plugins", "settings"]
        assert window._nav["projects"].isChecked()
        window._right_stack.setCurrentIndex(1)
        assert not window._nav["projects"].isChecked()
        window._nav["projects"].click()
        assert window._right_stack.currentIndex() == 0
        tabs = window._project_panel._tabs
        assert [tabs.tabText(i) for i in range(5)] == ["Actions", "Git", "Outils", "Snapshots", "Détails"]
        assert not any(tabs.tabIcon(i).isNull() for i in range(5))
    finally:
        window.close()
        window.deleteLater()


def test_two_digit_minor_versions_compare_as_numbers():
    assert self_update.is_newer("1.10.0", "1.9.0") and not self_update.is_newer("1.9.0", "1.10.0")
