"""Surveillance des projets : racine + .git, événements regroupés, sans boucle."""

from __future__ import annotations

import os
import sys
import time

import pytest
from core import native, watcher
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = QApplication.instance() or QApplication(sys.argv)

pytestmark = pytest.mark.skipif(not native.watcher_available(), reason="extension Rust absente")


def _wait(received, count=1, seconds=6.0):
    end = time.monotonic() + seconds
    while len(received) < count and time.monotonic() < end:
        _app.processEvents()
        time.sleep(0.02)
    return received


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "monprojet"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    return root


@pytest.fixture
def watched(project):
    pw = watcher.ProjectWatcher()
    received: list[str] = []
    pw.changed.connect(received.append)
    assert pw.set_projects([str(project)])
    yield pw, received
    pw.close()


def test_file_change_at_the_root_is_reported_once(project, watched):
    _pw, received = watched
    for i in range(4):
        (project / f"f{i}.txt").write_text("x")
    assert _wait(received) == [str(project)]
    _wait(received, 2, 1.0)
    assert received == [str(project)]                      # regroupé : un seul signal


def test_git_changes_are_reported_for_the_project(project, watched):
    _pw, received = watched
    (project / ".git" / "HEAD").write_text("ref: refs/heads/dev\n")
    assert _wait(received) == [str(project)]


def test_lock_files_and_deep_changes_are_ignored(project, watched):
    _pw, received = watched
    (project / ".git" / "index.lock").write_text("x")
    (project / ".git" / "index.lock").unlink()
    (project / "src").mkdir()
    _wait(received, 2, 1.5)
    # seule la création du dossier « src » à la racine compte ; la modification profonde suivante n'ajoute rien
    baseline = len(received)
    (project / "src" / "deep.py").write_text("x")
    _wait(received, baseline + 1, 1.5)
    assert len(received) == baseline


def test_same_project_list_does_not_recreate_the_watch(project, watched):
    pw, _received = watched
    first = pw._native
    assert pw.set_projects([str(project)]) and pw._native is first
    assert pw.set_projects([]) is False and pw._native is None


def test_missing_projects_are_skipped(project, tmp_path):
    pw = watcher.ProjectWatcher()
    assert pw.set_projects([str(tmp_path / "absent"), str(project)])
    pw.close()


def test_can_be_disabled(project, monkeypatch):
    monkeypatch.setenv("VOKTORA_NO_WATCH", "1")
    pw = watcher.ProjectWatcher()
    assert pw.set_projects([str(project)]) is False


def test_main_window_refreshes_the_selected_project_without_looping(isolated_data_dir, tmp_path, project, monkeypatch):
    import core
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))
    window = MainWindow()
    refreshed = []
    monkeypatch.setattr(window._project_panel, "refresh_status", lambda: refreshed.append(1))
    window._sel_path = project
    window._right_stack.setCurrentIndex(1)
    window._on_project_changed(str(project))
    window._on_project_changed(str(project))               # dans le délai de grâce : ignoré
    assert refreshed == [1]
    window.close()
