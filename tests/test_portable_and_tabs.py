"""Mode portable (données à côté de l'exécutable) et onglet actif mémorisé par projet."""

from __future__ import annotations

import os
import sys

import core
import pytest
from core import paths, startup_cache
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    folder = tmp_path / "appli"
    folder.mkdir()
    monkeypatch.delenv("VOKTORA_DATA_DIR", raising=False)
    monkeypatch.delenv("VOKTORA_PORTABLE", raising=False)
    monkeypatch.setattr(paths, "get_app_dir", lambda: folder)
    return folder


def test_flag_file_forces_data_next_to_the_app(app_dir, monkeypatch):
    monkeypatch.setattr(paths.constants, "IS_LINUX", True)
    monkeypatch.setattr(paths, "get_app_dir", lambda: app_dir)
    (app_dir / "portable.flag").write_text("")
    assert paths._resolve_data_dir() == app_dir / "data"


def test_env_variable_does_the_same(app_dir, monkeypatch):
    monkeypatch.setenv("VOKTORA_PORTABLE", "1")
    assert paths._resolve_data_dir() == app_dir / "data"


def test_system_install_without_flag_keeps_xdg_location(app_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(paths.constants, "IS_LINUX", True)
    system = tmp_path / "opt" / "voktora"
    system.mkdir(parents=True)
    monkeypatch.setattr(paths, "get_app_dir", lambda: type(system)("/opt/voktora"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths._resolve_data_dir() == tmp_path / "xdg" / "voktora"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="droits POSIX non root")
def test_read_only_app_folder_falls_back(app_dir, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VOKTORA_PORTABLE", "1")
    monkeypatch.setattr(paths.constants, "IS_LINUX", False)
    monkeypatch.setattr(paths, "_user_data_dir", lambda: tmp_path / "utilisateur")
    app_dir.chmod(0o500)
    try:
        assert paths._resolve_data_dir() == tmp_path / "utilisateur"
        assert "portable" in capsys.readouterr().err
    finally:
        app_dir.chmod(0o700)


def test_explicit_data_dir_wins_over_portable(app_dir, monkeypatch, tmp_path):
    monkeypatch.setenv("VOKTORA_PORTABLE", "1")
    monkeypatch.setenv("VOKTORA_DATA_DIR", str(tmp_path / "explicite"))
    assert paths._resolve_data_dir() == tmp_path / "explicite"


def test_active_tab_is_remembered_per_project(isolated_data_dir, tmp_path):
    from ui_project_panel import ProjectPanel
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    panel = ProjectPanel()
    panel.show()
    assert panel._tabs.count() >= 2
    panel.show_project(str(a))
    panel._tabs.setCurrentIndex(1)
    panel.show_project(str(b))
    panel._tabs.setCurrentIndex(0)
    panel.show_project(str(a))
    assert panel._tabs.currentIndex() == 1                   # retrouvé
    panel.show_project(str(b))
    assert panel._tabs.currentIndex() == 0
    assert panel.tab_memory() == {str(a): 1, str(b): 0}
    panel.close()


def test_tab_memory_is_restored_and_ignores_junk(isolated_data_dir, tmp_path):
    from ui_project_panel import TAB_MEMORY_MAX, ProjectPanel
    startup_cache.write_state(core.get_data_dir(), tabs={"/p": 1, "/q": "x", "/r": -4, "/s": 999})
    panel = ProjectPanel()
    assert panel.tab_memory() == {"/p": 1}
    for i in range(TAB_MEMORY_MAX + 20):
        panel._path = tmp_path / f"p{i}"
        panel._remember_tab(1)
    assert len(panel.tab_memory()) == TAB_MEMORY_MAX
    panel.close()
