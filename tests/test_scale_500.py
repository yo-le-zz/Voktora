"""Test de charge : 500 projets. Le vrai programme doit démarrer et se fermer proprement dans un délai raisonnable."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

SOURCES = Path(__file__).resolve().parents[1] / "voktora"
PROJECTS = 500
START_BUDGET = 40.0         # secondes : très large, c'est un détecteur de blocage ou de dérive grossière


def test_500_projects_start_and_exit_cleanly(tmp_path):
    data = tmp_path / "data"
    env = {**os.environ, "VOKTORA_DATA_DIR": str(data), "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(SOURCES)}
    init = f'''
import core, pathlib
from core import config_store
core.ensure_app_dirs(); core.set_storage_config(r"{tmp_path / "P"}"); core.vault_init("mot-de-passe-test-123")
cfg = config_store._load_config()
for i in range({PROJECTS}):
    d = pathlib.Path(r"{tmp_path / "P"}") / f"projet{{i:03}}"; (d / "src").mkdir(parents=True, exist_ok=True)
    (d / "README.md").write_text("x"); (d / "src" / "main.py").write_text("print(1)\\n")
    cfg.setdefault("projects", []).append({{"name": d.name, "path": str(d)}})
config_store._save_config(cfg)
'''
    subprocess.run([sys.executable, "-c", init], cwd=SOURCES, env=env, check=True, timeout=120)
    started = time.perf_counter()
    done = subprocess.run([sys.executable, str(SOURCES / "main.py")], cwd=SOURCES, timeout=START_BUDGET + 20,
                          env={**env, "VOKTORA_SMOKE_TEST": "1"}, capture_output=True, text=True, check=False)
    elapsed = time.perf_counter() - started
    assert done.returncode == 0, done.stderr[-2000:]
    shown = float(done.stdout.split("VOKTORA_SMOKE_OK")[1].split()[0])
    assert shown < START_BUDGET * 1000, f"fenêtre affichée après {shown:.0f} ms"
    assert elapsed < START_BUDGET + 15, f"processus terminé après {elapsed:.1f} s"
    assert not (data / "cache" / "running.marker").exists()
