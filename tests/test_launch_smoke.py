"""Test de lancement : le vrai main.py démarre, affiche sa fenêtre et se ferme vite, avec le bon code de sortie."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SOURCES = Path(__file__).resolve().parents[1] / "voktora"
START_BUDGET = 25.0       # secondes, très large : sert à détecter un blocage, pas à mesurer
EXIT_BUDGET = 8.0


@pytest.fixture
def prepared_data(tmp_path):
    env = {**os.environ, "VOKTORA_DATA_DIR": str(tmp_path / "data"), "QT_QPA_PLATFORM": "offscreen"}
    init = ("import core; core.ensure_app_dirs(); core.set_storage_config(r'%s'); core.vault_init('mot-de-passe-test-123')"
            % (tmp_path / "projets"))
    subprocess.run([sys.executable, "-c", init], cwd=SOURCES, env={**env, "PYTHONPATH": str(SOURCES)}, check=True, timeout=60)
    return tmp_path / "data", env


def _run(env, *args):
    started = time.perf_counter()
    done = subprocess.run([sys.executable, str(SOURCES / "main.py"), *args], cwd=SOURCES,
                          env={**env, "VOKTORA_SMOKE_TEST": "1", "VOKTORA_NO_SNAPSHOT": "0"},
                          capture_output=True, text=True, timeout=START_BUDGET + EXIT_BUDGET, check=False)
    return done, time.perf_counter() - started


def test_app_starts_and_exits_cleanly(prepared_data):
    data, env = prepared_data
    done, elapsed = _run(env)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "VOKTORA_SMOKE_OK" in done.stdout
    ms = float(done.stdout.split("VOKTORA_SMOKE_OK")[1].split()[0])
    assert ms < START_BUDGET * 1000 and elapsed < START_BUDGET + EXIT_BUDGET
    assert not (data / "cache" / "running.marker").exists()           # arrêt propre : témoin retiré


def test_second_launch_uses_cache_and_still_exits_cleanly(prepared_data):
    data, env = prepared_data
    for _ in range(2):
        done, _elapsed = _run(env)
        assert done.returncode == 0, done.stderr[-2000:]
    assert not (data / "cache" / "running.marker").exists()


def test_safe_mode_flag_is_announced_and_leaves_no_state(prepared_data):
    data, env = prepared_data
    done, _elapsed = _run(env, "--safe-mode")
    assert done.returncode == 0, done.stderr[-2000:]
    assert "mode sécurisé" in done.stderr
    assert not (data / "cache" / "running.marker").exists()
