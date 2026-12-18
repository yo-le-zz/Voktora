"""Le rapport de diagnostic est utile et ne contient ni secret ni donnée personnelle."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from core import report

SOURCES = Path(__file__).resolve().parents[1] / "voktora"


def test_report_has_the_useful_facts(isolated_data_dir):
    text = report.build_report()
    for expected in ("Voktora ", "Système :", "Python :", "Interface :", "Extension Rust :", "Mode sécurisé :",
                     "Dossier de données :"):
        assert expected in text, expected


def test_report_never_leaks_home_or_secrets(isolated_data_dir, monkeypatch):
    home = Path.home()
    (isolated_data_dir / "config.json").write_text('{"github_token": "ghp_SECRET123"}') if isolated_data_dir.is_dir() else None
    text = report.build_report()
    assert "ghp_SECRET123" not in text and "token" not in text.lower()
    assert str(home) not in text or str(home) == "/"


def test_cli_prints_report_without_opening_a_window(tmp_path):
    done = subprocess.run([sys.executable, str(SOURCES / "main.py"), "--diagnostic-report"], cwd=SOURCES, timeout=60,
                          capture_output=True, text=True, check=False,
                          env={**__import__("os").environ, "VOKTORA_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"})
    assert done.returncode == 0 and done.stdout.startswith("Voktora ")
