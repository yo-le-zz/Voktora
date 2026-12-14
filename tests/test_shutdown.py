"""Fermeture : rapide, sans parcours du dossier des projets, et garantie."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sync.store import PART_SUFFIX, LocalStore

SOURCES = Path(__file__).resolve().parents[1] / "voktora"


class _IO:
    def __init__(self, root):
        self.root = root

    def projects_root(self):
        return self.root


def _store(tmp_path):
    (tmp_path / "P").mkdir()
    return LocalStore(settings=None, config_io=_IO(tmp_path / "P"), state_dir=tmp_path / "state")


def test_purge_never_walks_the_projects_folder(tmp_path, monkeypatch):
    store = _store(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("parcours complet interdit à la fermeture")

    monkeypatch.setattr(Path, "rglob", forbidden)
    assert store.purge_partials(max_age=0) == 0


def test_purge_removes_only_journaled_partials(tmp_path):
    store = _store(tmp_path)
    partial = tmp_path / "P" / f"a{PART_SUFFIX}"
    partial.write_text("x")
    innocent = tmp_path / "P" / "important.txt"
    innocent.write_text("y")
    store._track_partial(partial)
    store._track_partial(innocent)          # journal altéré : ne doit rien supprimer d'autre
    assert store.purge_partials(max_age=-1) == 1
    assert not partial.exists() and innocent.exists()


def test_corrupted_journal_is_ignored(tmp_path):
    store = _store(tmp_path)
    store.state_dir.mkdir()
    store._journal.write_text("pas du json\n42\n\n", encoding="utf-8")
    assert store.purge_partials(max_age=0) == 0


def test_finalize_runs_atexit_and_ignores_stuck_threads():
    code = (
        "import atexit, threading, time\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "from core import shutdown\n"
        "atexit.register(lambda: print('nettoye'))\n"
        "ThreadPoolExecutor(1).submit(time.sleep, 60)\n"
        "threading.Thread(target=time.sleep, args=(60,)).start()\n"
        "shutdown.enable()\n"
        "shutdown.finalize(3)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=SOURCES, capture_output=True, text=True,
                          timeout=20, check=False)
    assert done.returncode == 3, done.stderr
    assert "nettoye" in done.stdout


def test_watchdog_kills_a_frozen_close():
    code = (
        "import time\n"
        "from core import shutdown\n"
        "shutdown.enable()\n"
        "shutdown.arm(0.5)\n"
        "time.sleep(60)\n"
    )
    assert subprocess.run([sys.executable, "-c", code], cwd=SOURCES, timeout=20, check=False).returncode == 0
