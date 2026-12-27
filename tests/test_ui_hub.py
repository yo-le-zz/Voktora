"""Écran des projets Qt Quick : chargement, sélection, ouverture, recherche, repli ; clic de la liste classique."""

from __future__ import annotations

import core
import pytest
import theme_manager
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ui_hub = pytest.importorskip("ui_hub")


@pytest.fixture
def browser(tmp_path):
    QApplication.instance() or QApplication([])
    entries = []
    for name, language in (("alpha", "Python"), ("beta", "Rust"), ("gamma", "Lua")):
        (tmp_path / name).mkdir()
        entries.append({"path": str(tmp_path / name), "name": name, "language": language})
    widget = ui_hub.HubBrowser()
    widget.populate(entries)
    yield widget
    widget.deleteLater()


def paths(browser) -> list[str]:
    return [row["path"] for row in browser.hub.model.rows]


def test_scene_loads_without_errors(browser):
    assert browser.view.rootObject() is not None and not browser.view.errors()
    assert browser.hub.model.rowCount() == 3


def test_click_opens_every_time(browser):
    opened = []
    browser.project_selected.connect(opened.append)
    browser.hub.activate(paths(browser)[0])
    browser.hub.activate(paths(browser)[0])
    assert opened == [paths(browser)[0]] * 2


def test_selection_mode_selects_instead_of_opening(browser):
    opened, asked = [], []
    browser.project_selected.connect(opened.append)
    browser.hub.menu_requested.disconnect()
    browser.hub.menu_requested.connect(asked.append)
    first, second, third = paths(browser)
    browser.hub.toggle(first)                      # le rond : entre en mode sélection
    browser.hub.activate(second)
    assert browser.hub.selecting and not opened and browser.hub.picked == {first, second}
    browser.hub.menu("")
    browser.hub.menu(third)                        # clic droit hors sélection : ce projet seul
    assert asked == [[first, second], [third]]
    browser.hub.selecting = False
    assert not browser.hub.picked and not any(row["picked"] for row in browser.hub.model.rows)


def test_search_and_removed_projects(browser):
    browser.get_search_widget().setFocus()
    browser.filter("beta")
    assert [row["name"] for row in browser.hub.model.rows] == ["beta"]
    browser.get_search_widget().clear()
    browser.hub.selectAll()
    browser.populate(browser._entries[:1])
    assert len(browser.hub.picked) == 1


def test_view_state_is_saved_only_on_user_changes(browser):
    states = []
    browser.view_state_changed.connect(lambda *s: states.append(s))
    browser.set_view_state("list", core.DEFAULT_GROUP, core.DEFAULT_SORT)
    assert states == [] and browser.hub.cards is False
    browser.hub.cards = True
    assert states == [("grid", core.DEFAULT_GROUP, core.DEFAULT_SORT)]


def test_old_default_theme_becomes_sober_only_once():
    app = QApplication.instance() or QApplication([])
    config = {**core.get_app_config(), "theme": "default"}
    config.pop("sobre_applied", None)
    core.set_app_config(config)
    theme_manager.apply_theme_to_app(app)
    assert core.get_app_config()["theme"] == "sobre"
    core.set_app_config({**core.get_app_config(), "theme": "default"})      # rechoisi par l'utilisateur
    theme_manager.apply_theme_to_app(app)
    assert core.get_app_config()["theme"] == "default"


def test_classic_list_reopens_the_current_project(tmp_path):
    from ui_project_view import ProjectListView
    QApplication.instance() or QApplication([])
    view = ProjectListView()
    view.populate([{"path": str(tmp_path), "name": "seul"}])
    view.resize(300, 200)
    view.show()
    opened = []
    view.project_selected.connect(opened.append)
    item = next(view._iter_project_items())
    where = view._tree.visualItemRect(item).center()
    for _ in range(2):
        QTest.mouseClick(view._tree.viewport(), Qt.LeftButton, pos=where)
        QTest.qWait(QApplication.doubleClickInterval() + 20)
    assert opened == [str(tmp_path)] * 2
