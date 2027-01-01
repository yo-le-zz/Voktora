"""Entrées hostiles ou abîmées contre les lecteurs de fichiers et les fonctions d'isolement."""

from __future__ import annotations

import importlib
import json
import random
import sys
import time
import types
from pathlib import Path

import ci_local
import core
import pytest
import skins

PLUGINS = Path(__file__).resolve().parent.parent / "marketplace" / "plugins"


def load(plugin: str, module: str):
    name = plugin.replace("-", "_") + "_under_fuzz"
    if name not in sys.modules:
        package = types.ModuleType(name)
        package.__path__ = [str(PLUGINS / plugin)]
        sys.modules[name] = package
    return importlib.import_module(f"{name}.{module}")


def workflow(tmp_path: Path, text: str):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "w.yml").write_text(text, encoding="utf-8")
    return ci_local.load(tmp_path)


def test_a_matrix_bomb_is_bounded(tmp_path):
    matrix = ", ".join(f"k{i}: [{', '.join(map(str, range(40)))}]" for i in range(12))       # 40^12 combinaisons
    started = time.monotonic()
    plan = workflow(tmp_path, f"jobs:\n  x:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix: {{{matrix}}}\n"
                              "    steps: [{run: echo}]\n")
    assert len(plan.jobs) == ci_local.MAX_MATRIX and time.monotonic() - started < 3


def test_alias_bombs_and_huge_files_are_refused(tmp_path):
    bomb = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"{n}: &{n} [{', '.join(['*' + p] * 9)}]\n" for p, n in zip("abcdefgh", "bcdefghi", strict=False))
    started = time.monotonic()
    plan = workflow(tmp_path, bomb + "env: {X: *i}\njobs:\n  x:\n    runs-on: ubuntu-latest\n    steps: [{run: echo}]\n")
    assert plan.jobs == [] and any("illisible" in p for p in plan.problems) and time.monotonic() - started < 3
    plan = workflow(tmp_path, "#" * (ci_local.MAX_FILE + 1) + "\njobs: {}\n")
    assert any("illisible" in p for p in plan.problems)


ODD = [None, 1, True, "x", "", [], [1], {}, {"a": 1}, "${{ secrets.X }}", ["ubuntu-latest", 3], {"matrix": 5},
       {"matrix": {"include": [1, {"a": 2}]}}, -1, "windows-latest"]


@pytest.mark.parametrize("seed", range(8))
def test_random_workflows_never_crash(tmp_path, seed):
    rng = random.Random(seed)
    keys = ("runs-on", "strategy", "env", "steps", "needs", "container", "uses", "name", "services", "timeout-minutes")
    step_keys = ("run", "uses", "with", "env", "if", "name", "shell", "working-directory")
    for _ in range(60):
        def pick():
            return rng.choice(ODD)
        job = {k: pick() for k in rng.sample(keys, rng.randint(0, len(keys)))}
        if rng.random() < 0.8:
            job["steps"] = [{k: pick() for k in rng.sample(step_keys, rng.randint(0, 5))} for _ in range(3)]
            if rng.random() < 0.5:
                job["steps"].append({"uses": "actions/setup-python@v5", "with": pick()})
        plan = workflow(tmp_path, json.dumps({"env": pick(), "jobs": {"x": job}}))   # du JSON est du YAML
        for found in plan.jobs:
            ci_local.command(found, tmp_path, "n")
            ci_local.script_of(found)


@pytest.mark.parametrize("seed", range(6))
def test_random_bytes_never_crash_the_parsers(seed):
    rng = random.Random(seed)
    alphabet = "def class (){}[]<>=\"' \n\t#/*:;.,!?$\\éà\x00_abcXYZ0123456789"
    health, conventions = load("code-inspector", "services.health"), load("code-inspector", "services.conventions")
    stats = load("bilan", "stats")
    for _ in range(40):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 400)))
        for name in ("a.py", "a.js", "a.rs", "a.h", "a.sh", "a.html"):
            conventions.check_text(name, text)
            health.scan_text(name, text)
        stats.summarize({"p": stats.parse(text, set())})
        with pytest.raises(skins.SkinError):
            skins.parse_catalog(text.encode("utf-8", "replace"))


def test_long_lines_do_not_freeze_the_pattern_search():
    health = load("code-inspector", "services.health")
    started = time.monotonic()
    for text in ("password" * 20_000, "execute('select " + "a" * 100_000, "curl " + "x " * 50_000, "<img " * 20_000):
        health.scan_text("a.py", text)
        health.scan_text("a.sh", text)
        load("code-inspector", "services.conventions").check_text("a.html", text)
    assert time.monotonic() - started < 10


def test_sandbox_read_only_means_a_copy_for_webassembly(tmp_path, monkeypatch):
    engine, main = load("sandbox", "engine"), load("sandbox", "main")
    monkeypatch.setattr(engine, "available", lambda _l: "")
    project = tmp_path / "p"
    project.mkdir()
    seen = []

    class Api:
        def run(self, args, cwd=None, timeout=30):
            seen.append(cwd)
            return 0, ""

    main.Panel.execute(types.SimpleNamespace(api=Api()), engine.Profile(level="wasm", command="a.wasm", files="ro"), project)
    assert seen[0] != project


def test_paths_that_would_change_the_docker_mount_are_refused(tmp_path):
    engine = load("sandbox", "engine")
    if sys.platform.startswith("win"):
        pytest.skip("« : » impossible dans un nom Windows")
    with pytest.raises(engine.SandboxError):
        engine.command(engine.Profile(), tmp_path / "a:/etc")


def test_test_zone_is_never_created_inside_its_project(tmp_path):
    zone = load("zone-test", "zone")
    (tmp_path / "f").write_text("x")
    with pytest.raises(zone.ZoneError):
        zone.create(tmp_path, tmp_path / "data" / "zones")


def test_damaged_time_machine_settings_are_ignored():
    import timemachine
    saved = core.get_app_config()
    try:
        for bad in (3, [], {"/p": 5}, {"/p": {"every_min": "x", "max_mb": None, "enabled": "oui"}}):
            core.set_app_config({**saved, "timemachine": bad})
            assert timemachine.settings("/p") == timemachine.DEFAULTS and timemachine.watched() == []
            assert isinstance(timemachine.watched(), list)
    finally:
        core.set_app_config(saved)
