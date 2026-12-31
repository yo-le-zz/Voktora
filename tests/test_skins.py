"""Skins : validation (données seulement), enregistrement, application, dispositions QML et fenêtre."""

from __future__ import annotations

import json

import core
import pytest
import skins
from PySide6.QtCore import QEventLoop, Qt, QTimer, qInstallMessageHandler
from PySide6.QtWidgets import QApplication


@pytest.fixture(autouse=True)
def clean_skin():
    saved = core.get_app_config()
    yield
    for ident in set(skins.all_skins()) - set(skins.BUILTIN):
        skins.delete(ident)
    core.set_app_config(saved)


def custom(**extra) -> dict:
    return {"id": "mon-skin", "name": "Mon skin", "layout": "city", **extra}


@pytest.mark.parametrize("bad", [
    custom(layout="../x"), custom(sidebar="top"), custom(id="../evil"), custom(id="a"), custom(qml="Item {}"),
    custom(colors={"blue": "red;}"}), custom(colors={"autre": "#000000"}), custom(name=""), custom(theme=3), [],
])
def test_invalid_skins_are_refused(bad):
    with pytest.raises(skins.SkinError):
        skins.validate(bad)


def test_save_apply_override_and_delete(tmp_path):
    skins.save(custom(colors={"blue": "#112233"}))
    skin = skins.apply("mon-skin", {"sidebar": "right"})
    assert skins.current() == skin and skin["sidebar"] == "right" and skin["colors"] == {"blue": "#112233"}
    skins.delete("mon-skin")
    assert skins.current()["id"] == "sobre"
    with pytest.raises(skins.SkinError):
        skins.save(custom(id="galaxie"))
    big = tmp_path / "big.json"
    big.write_text(json.dumps(custom(description="x" * 20_000)))
    with pytest.raises(skins.SkinError, match="grand"):
        skins.load_file(big)


def test_damaged_file_and_damaged_config_fall_back():
    skins.user_dir().mkdir(parents=True, exist_ok=True)
    broken = skins.user_dir() / "casse.json"
    broken.write_text("{")
    assert "casse" not in skins.all_skins()
    broken.unlink()
    core.set_app_config({**core.get_app_config(), "skin": {"id": "nope", "overrides": {"layout": "nope"}}})
    assert skins.current()["id"] == "sobre"


def wait(ms: int = 150) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@pytest.mark.parametrize("ident", list(skins.BUILTIN))
def test_every_builtin_layout_renders_without_qml_warnings(tmp_path, ident):
    ui_hub = pytest.importorskip("ui_hub")
    QApplication.instance() or QApplication([])
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.py").write_text("x")
    messages: list[str] = []
    previous = qInstallMessageHandler(lambda _t, _c, text: messages.append(text))
    try:
        skins.apply(ident)
        browser = ui_hub.HubBrowser()
        browser.resize(900, 600)
        browser.populate([{"path": str(tmp_path / "p"), "name": "p", "language": "Python"},
                          {"path": str(tmp_path / "absent"), "name": "absent", "language": ""}])
        browser.show()
        wait()
        assert browser.hub.layout == skins.BUILTIN[ident]["layout"]
        opened: list[str] = []
        browser.project_selected.connect(opened.append)
        browser.hub.click(str(tmp_path / "p"), Qt.LeftButton.value, 0)
        browser.hub.click(str(tmp_path / "p"), Qt.LeftButton.value, Qt.ControlModifier.value)
        assert opened == [str(tmp_path / "p")] and browser.hub.picked == {str(tmp_path / "p")}
        browser.close()
        browser.deleteLater()
        wait(20)
    finally:
        qInstallMessageHandler(previous)
    assert not [m for m in messages if ".qml" in m], messages


def test_dialog_applies_the_parts():
    from ui_dialogs.skins_dialog import SkinsDialog
    QApplication.instance() or QApplication([])
    applied = []
    dialog = SkinsDialog(lambda: applied.append(True))
    dialog._reload("galaxie")
    dialog.sidebar_box.setCurrentIndex(dialog.sidebar_box.findData("right"))
    assert not dialog.delete_button.isEnabled()
    dialog.apply()
    assert applied and skins.current()["layout"] == "galaxy" and skins.current()["sidebar"] == "right"


def test_published_catalog_is_fully_valid_and_https_only(monkeypatch):
    from pathlib import Path

    from plugins import market
    raw = (Path(__file__).resolve().parents[1] / "marketplace" / "skins" / "index.json").read_bytes()
    assert len(skins.parse_catalog(raw)) == len(json.loads(raw)["skins"])
    monkeypatch.setattr(market, "base_url", lambda: "http://example.org")
    with pytest.raises(skins.SkinError, match="https"):
        skins.fetch_catalog()
    for bad in (b"{", b"[]", b'{"version": 2, "skins": []}', b'{"version": 1, "skins": 3}'):
        with pytest.raises(skins.SkinError):
            skins.parse_catalog(bad)


@pytest.mark.parametrize("style", list(skins.STYLES))
def test_style_and_icon_pack_apply_to_widgets(style):
    import icons
    import theme_manager
    app = QApplication.instance() or QApplication([])
    skins.apply("sobre", {"style": style, "icons": "contour", "tint": "accent"})
    theme_manager.apply_theme_to_app(app)
    assert f"border-radius: {skins.radius()}px" in app.styleSheet()
    assert icons.variant_id("mdi:folder") == "mdi:folder-outline"
    skins.apply("sobre", {"icons": "plein"})
    theme_manager.apply_theme_to_app(app)
    assert icons.variant_id("mdi:folder-outline") == "mdi:folder"
    skins.apply("sobre")
    theme_manager.apply_theme_to_app(app)


def test_groups_collapse_and_drop_changes_the_category(tmp_path):
    ui_hub = pytest.importorskip("ui_hub")
    QApplication.instance() or QApplication([])
    browser = ui_hub.HubBrowser()
    hub = browser.hub
    moved = []
    hub.drop_requested.disconnect()
    hub.drop_requested.connect(lambda *a: moved.append(a))
    browser.populate([{"path": str(tmp_path), "name": "p"}])
    hub.collapse("Travail")
    assert hub.collapsed == ["Travail"]
    hub.drop(str(tmp_path), hub.model.rows[0]["gkey"])
    hub.drop(str(tmp_path), "autre")
    assert moved == [(str(tmp_path), "category", "autre")]
    browser.deleteLater()


def find_item(item, name):
    if item.objectName() == name:
        return item
    for child in item.childItems():
        if found := find_item(child, name):
            return found
    return None


def make_browser(tmp_path, entries=("alpha", "beta")):
    ui_hub = pytest.importorskip("ui_hub")
    QApplication.instance() or QApplication([])
    browser = ui_hub.HubBrowser()
    for name in entries:
        (tmp_path / name).mkdir(exist_ok=True)
    browser.resize(900, 600)
    browser.populate([{"path": str(tmp_path / n), "name": n, "emoji": "mdi:rocket-launch"} for n in entries])
    browser.show()
    return browser


def test_project_icons_are_images_never_raw_identifiers(tmp_path):
    browser = make_browser(tmp_path)
    assert all(row["icon"].startswith("image://vk/") for row in browser.hub.model.rows)
    browser.populate([{"path": str(tmp_path / "alpha"), "name": "alpha"}])          # sans icône : un dossier
    assert "folder" in browser.hub.model.rows[0]["icon"]
    browser.deleteLater()


def test_best_match_is_flagged(tmp_path):
    browser = make_browser(tmp_path, ("my-beta", "beta", "betamax"))
    skins.apply("sobre", {"spotlight": True})
    browser.hub.refresh_colors()
    browser.hub.search = "beta"
    assert [r["name"] for r in browser.hub.model.rows if r["best"]] == ["beta"]
    assert browser.hub.spotlight and browser.hub.model.rows[browser.hub.bestIndex]["name"] == "beta"
    browser.hub.search = ""
    assert not browser.hub.spotlight
    browser.deleteLater()


def test_dragging_a_star_moves_it_only_in_selection_mode(tmp_path):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest
    skins.apply("galaxie")
    core.set_app_config({**core.get_app_config(), "galaxy_positions": {}})
    browser = make_browser(tmp_path, ("alpha",))
    wait()

    def drag() -> None:
        star = find_item(browser.view.rootObject(), "star:alpha")
        start = star.mapToScene(QPointF(star.width() / 2, star.height() / 2)).toPoint()
        QTest.mousePress(browser.view, Qt.LeftButton, pos=start)
        for step in (10, 30, 60):
            QTest.mouseMove(browser.view, start + QPoint(step, 0))
            wait(20)
        QTest.mouseRelease(browser.view, Qt.LeftButton, pos=start + QPoint(60, 0))
        wait(50)

    before = browser.hub.model.rows[0]["gx"]
    drag()
    assert browser.hub.model.rows[0]["gx"] == before
    browser.hub.selecting = True
    drag()
    assert browser.hub.model.rows[0]["gx"] != before
    assert str(tmp_path / "alpha") in core.get_app_config()["galaxy_positions"]
    assert browser.hub.details(str(tmp_path / "alpha"))["name"] == "alpha"
    browser.hub.setPref("panel", "right")
    browser.hub.setPref("stars", 7)                                # valeur inconnue : repli sur la normale
    assert browser.hub.prefs == {"panel": "right", "stars": 300}
    browser.deleteLater()


def test_online_catalog_button_installs_the_chosen_skin(monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from ui_dialogs.skins_dialog import SkinsDialog
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(skins, "fetch_catalog", lambda: [skins.validate(custom(description="test"))])
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: (a[3][0], True))
    dialog = SkinsDialog(lambda: None)
    dialog._catalog()
    assert "mon-skin" in skins.all_skins()
