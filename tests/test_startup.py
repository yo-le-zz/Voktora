"""Lancement : image en cache, fenêtre vide immédiate, dialogues chargés à la demande."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import core
import pytest
from core import startup_cache
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SOURCES = Path(__file__).resolve().parents[1] / "voktora"
_app = QApplication.instance() or QApplication(sys.argv)


def test_snapshot_round_trip_is_private(tmp_path):
    assert startup_cache.load(tmp_path) is None
    pixmap = QPixmap(40, 30)
    pixmap.fill()
    startup_cache.save(tmp_path, pixmap)
    path = startup_cache.load(tmp_path)
    assert path is not None and not QPixmap(str(path)).isNull()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_snapshot_can_be_disabled_and_is_erased(tmp_path, monkeypatch):
    pixmap = QPixmap(4, 4)
    pixmap.fill()
    startup_cache.save(tmp_path, pixmap)
    monkeypatch.setenv("VOKTORA_NO_SNAPSHOT", "1")
    assert startup_cache.load(tmp_path) is None
    assert not startup_cache.snapshot_path(tmp_path).exists()


def test_dialogs_are_imported_on_demand(tmp_path):
    code = ("import sys, ui_dialogs\n"
            "assert 'ui_dialogs.shop_dialog' not in sys.modules\n"
            "ui_dialogs.ShopDialog\n"
            "assert 'ui_dialogs.shop_dialog' in sys.modules\n")
    env = {**os.environ, "VOKTORA_DATA_DIR": str(tmp_path / "data")}     # le sous-processus n'hérite pas du conftest
    subprocess.run([sys.executable, "-c", code], cwd=SOURCES, env=env, check=True, timeout=60)


def test_every_exported_dialog_resolves():
    import ui_dialogs
    for name in ui_dialogs.__all__:
        assert getattr(ui_dialogs, name) is not None
    with pytest.raises(AttributeError):
        ui_dialogs.Absent  # noqa: B018


def test_prewarm_imports_everything():
    import ui_dialogs
    queue = []
    ui_dialogs.prewarm(queue.append)
    while queue:
        queue.pop()()
    assert all(f"ui_dialogs.{m}" in sys.modules for m in ui_dialogs._EXPORTS.values())


def test_deferred_window_is_filled_only_once(isolated_data_dir, tmp_path, monkeypatch):
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))
    calls = []
    monkeypatch.setattr(MainWindow, "_refresh_all", lambda self: calls.append(1))
    window = MainWindow(deferred=True)
    assert not calls
    window.finish_startup()
    window.finish_startup()
    assert len(calls) == 1
    window.close()


def test_state_cache_survives_corruption(tmp_path):
    assert startup_cache.read_state(tmp_path) == {}
    startup_cache.write_state(tmp_path, health=[1, 2, 3])
    startup_cache.write_state(tmp_path, geometry="abc")
    assert startup_cache.read_state(tmp_path) == {"health": [1, 2, 3], "geometry": "abc"}
    (tmp_path / "cache" / "state.json").write_text("{cassé")
    assert startup_cache.read_state(tmp_path) == {}
    assert not startup_cache.valid_counts([1, -1, 0]) and not startup_cache.valid_counts("123")


def test_close_saves_window_state_only_in_the_real_app(isolated_data_dir, tmp_path, monkeypatch):
    from core import shutdown
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))

    window = MainWindow()
    window.show()
    window.close()
    assert "geometry" not in startup_cache.read_state(core.get_data_dir())     # tests : rien n'est mémorisé
    assert startup_cache.load(core.get_data_dir()) is None

    monkeypatch.setattr(shutdown, "_enabled", True)
    monkeypatch.setattr(shutdown, "arm", lambda *_a, **_k: None)
    window = MainWindow()
    window.show()
    window.close()
    saved = startup_cache.read_state(core.get_data_dir())
    assert saved.get("geometry") and startup_cache.load(core.get_data_dir()) is not None


def test_callbacks_after_close_do_nothing(isolated_data_dir, tmp_path):
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))
    window = MainWindow(deferred=True)
    window.close()
    window.finish_startup()                              # ne doit ni remplir la fenêtre ni démarrer de plugins
    assert window._started is False
