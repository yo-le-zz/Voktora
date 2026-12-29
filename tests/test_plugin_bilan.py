"""Mon bilan : lecture de Git, calculs, profil et fenêtre."""

from __future__ import annotations

import datetime as dt
import importlib
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

PLUGIN = Path(__file__).resolve().parent.parent / "marketplace" / "plugins" / "bilan"


@pytest.fixture(scope="module")
def mod():
    name = "bilan_plugin"
    package = types.ModuleType(name)
    package.__path__ = [str(PLUGIN)]
    sys.modules[name] = package
    yield lambda module: importlib.import_module(f"{name}.{module}")
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        del sys.modules[key]


def stamp(*args) -> int:
    return int(dt.datetime(*args).timestamp())


def test_parse_filters_authors_and_reads_numstat(mod):
    text = "\x01100|Me@x.org\n\n3\t1\ta.py\n-\t-\timg.png\n\x01200|other@x.org\n9\t9\tb.rs\n"
    stats = mod("stats")
    assert stats.parse(text, {"me@x.org"}) == [(100, [("a.py", 3, 1), ("img.png", 0, 0)])]
    assert len(stats.parse(text, set())) == 2
    assert stats.since("month", dt.date(2026, 12, 28)).startswith("2026-12-01")
    assert stats.since("year", dt.date(2026, 12, 28)).startswith("2026-01-01") and stats.since("all", dt.date.today()) is None


def test_summary_and_profile(mod):
    stats = mod("stats")
    commits = [(stamp(2026, 12, day, 23, 0), [("a.py", 10, 2), ("lock.json", 500, 0)]) for day in range(1, 9)]
    summary = stats.summarize({"p": commits})
    assert (summary["commits"], summary["added"], summary["removed"]) == (8, 80, 16)
    assert summary["streak"] == 8 and summary["languages"] == [("Python", 96)] and summary["hours"][23] == 8
    titles = [t for t, _ in stats.personality(summary)]
    assert "Oiseau de nuit" in titles and "Marathonien" in titles
    assert stats.personality(stats.summarize({}))[0][0] == "Page blanche"
    assert "Python" in stats.markdown("all", summary)


@pytest.mark.skipif(not shutil.which("git"), reason="git absent")
def test_window_reads_a_real_repository(mod, tmp_path):
    QApplication.instance() or QApplication([])
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "me@x.org"], ["config", "user.name", "me"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\ny = 2\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "x", "--no-gpg-sign"], cwd=repo, check=True)

    class Api:
        def run(self, args, cwd=None, timeout=30):
            done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
            return done.returncode, done.stdout

        def projects(self):
            return [{"path": str(repo), "name": "repo"}, {"path": str(tmp_path / "absent"), "name": "absent"}]

        def run_async(self, work, done, error):
            done(work())

        def set_clipboard_text(self, text):
            self.clip = text

    api = Api()
    window = mod("main").Recap(api)
    for index in range(window.period.count()):
        window.period.setCurrentIndex(index)
        window.refresh()
        assert window.summary["commits"] == 1 and window.summary["added"] == 2
    window.resize(900, 700)
    assert not window.grab().isNull()
    window.copy.click()
    assert "1 commits" in api.clip
