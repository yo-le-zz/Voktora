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
