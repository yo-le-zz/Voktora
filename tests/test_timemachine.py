"""Time machine : points, plafond d'espace, voyage à une date, reconstitution, fenêtre."""

from __future__ import annotations

import os
from datetime import datetime, timedelta

import core
import pytest
import timemachine
from PySide6.QtWidgets import QApplication


@pytest.fixture
def project(tmp_path):
    saved = core.get_app_config()
    root = tmp_path / f"tm-{tmp_path.name}"
    root.mkdir()
    (root / "a.txt").write_text("un")
    yield root
    for snap in timemachine.points(root):
        snap.path.unlink()
    core.set_app_config(saved)


def touch(path, text):
    path.write_text(text)
    later = path.stat().st_mtime + 5
    os.utime(path, (later, later))


def test_capture_only_when_something_changed(project):
    assert timemachine.at(project, datetime.now()) is None            # pas historisé
    assert timemachine.capture(project) and timemachine.capture(project) is None
    touch(project / "a.txt", "deux")
    (project / "b.txt").write_text("b")
    assert timemachine.capture(project)
    first, second = timemachine.points(project)
    assert timemachine.changes(project, second).keys() == {"a.txt", "b.txt"}
    assert timemachine.at(project, datetime.now() + timedelta(seconds=2)).path == second.path
    assert timemachine.at(project, datetime.now() - timedelta(days=1)) is None
    copy = timemachine.rebuild(first, project.parent / "copie")
    assert (copy / "a.txt").read_text() == "un" and not (copy / "b.txt").exists()
    assert (project / "a.txt").read_text() == "deux"                   # original intact
    with pytest.raises(FileExistsError):
        timemachine.rebuild(first, copy)


def test_space_limit_keeps_the_latest_and_settings_are_bounded(project, monkeypatch):
    assert timemachine.configure(project, every_min=1, max_mb=1, enabled=True) == {
        "enabled": True, "every_min": 5, "max_mb": 20}
    monkeypatch.setattr(timemachine, "settings", lambda _p: {"max_mb": 0, "every_min": 5, "enabled": True})
    for i in range(3):
        touch(project / "a.txt", f"v{i}")
        timemachine.capture(project)
    assert len(timemachine.points(project)) == 1


def test_due_projects_follow_the_interval(project):
    timemachine.configure(project, enabled=True, every_min=60)
    assert str(project) in timemachine.due()
    assert timemachine.capture_due() == 1 and str(project) not in timemachine.due()
    assert str(project) in timemachine.due(datetime.now() + timedelta(hours=2))


def test_dialog_explains_an_unhistorized_project_then_lists_points(project):
    from ui_dialogs.timemachine_dialog import TimeMachineDialog
    QApplication.instance() or QApplication([])
    dialog = TimeMachineDialog(project)
    assert "pas historisé" in dialog.status.text() and not dialog.build.isEnabled()
    timemachine.capture(project)
    dialog.reload()
    assert dialog.points.count() == 1 and dialog.build.isEnabled()
    dialog.enabled.setChecked(True)
    assert str(project) in timemachine.watched()
    dialog.moment.setDateTime(dialog.moment.dateTime().addDays(-3))
    assert "pas encore historisé" in dialog.status.text() and not dialog.build.isEnabled()


def test_dialog_buttons_really_work(project, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from ui_dialogs.timemachine_dialog import TimeMachineDialog
    QApplication.instance() or QApplication([])
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: errors.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    out = tmp_path / "copies"
    out.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(out))
    dialog = TimeMachineDialog(project)
    dialog._capture()
    assert not errors and dialog.points.count() == 1
    dialog._capture()
    assert "Rien n'a changé" in dialog.status.text()
    dialog.build.click()
    assert not errors and (next(out.iterdir()) / "a.txt").read_text() == "un"
