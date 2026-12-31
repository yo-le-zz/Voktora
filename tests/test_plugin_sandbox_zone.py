"""Sandbox (commandes d'isolement) et Zone de test (copie, comparaison, fusion prudente)."""

from __future__ import annotations

import importlib
import os
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

PLUGINS = Path(__file__).resolve().parent.parent / "marketplace" / "plugins"


def load(plugin: str, module: str):
    name = plugin.replace("-", "_") + "_under_test"
    if name not in sys.modules:
        package = types.ModuleType(name)
        package.__path__ = [str(PLUGINS / plugin)]
        sys.modules[name] = package
    return importlib.import_module(f"{name}.{module}")


def test_docker_is_locked_down_by_default(tmp_path):
    engine = load("sandbox", "engine")
    args = engine.command(engine.Profile(env={"A": "b c"}), tmp_path)
    assert args[args.index("--network") + 1] == "none" and "ALL" in args and f"{tmp_path}:/work:ro" in args
    assert "A=b c" in args and "--privileged" not in args and args[-2:] == ["-c", "ls -la"]
    open_net = engine.command(engine.Profile(network=True, files="rw"), tmp_path)
    assert "--network" not in open_net and f"{tmp_path}:/work" in open_net


def test_bwrap_and_wasm(tmp_path):
    engine = load("sandbox", "engine")
    args = engine.command(engine.Profile(level="bwrap"), tmp_path)
    assert "--clearenv" in args and "--share-net" not in args and "--ro-bind" in args
    wasm = engine.command(engine.Profile(level="wasm", command="app.wasm x"), tmp_path)
    assert wasm[-2:] == [str(tmp_path / "app.wasm"), "x"]
    for bad in (engine.Profile(image="--privileged"), engine.Profile(command=" "), engine.Profile(level="autre"),
                engine.Profile(level="wasm", command="../x.wasm"), engine.Profile(level="wasm", command="ls")):
        with pytest.raises(engine.SandboxError):
            engine.command(bad, tmp_path)
    assert engine.parse_env("# c\nA=1=2\n") == {"A": "1=2"}
    with pytest.raises(engine.SandboxError):
        engine.parse_env("pas une variable")


class Api:
    def __init__(self, data):
        self.data_dir, self.files, self.commands = data, {}, []

    def read_text(self, name, default=None):
        return self.files.get(name, default)

    def write_text(self, name, text):
        self.files[name] = text

    def run(self, args, cwd=None, timeout=30):
        self.commands.append((args, cwd))
        return 0, "sortie"

    def run_async(self, work, done, error):
        done(work())

    def confirm(self, *_):
        return True


def test_sandbox_panel_runs_on_a_disposable_copy_and_remembers(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    engine, main = load("sandbox", "engine"), load("sandbox", "main")
    monkeypatch.setattr(engine, "available", lambda _l: "")
    project = tmp_path / "p"
    project.mkdir()
    (project / "a.txt").write_text("x")
    api = Api(tmp_path / "data")
    panel = main.Panel(api)
    panel.set_project(project)
    panel.files.setCurrentIndex(panel.files.findData("copy"))
    panel.command.setText("cat a.txt")
    panel.launch()
    assert "sortie" in panel.output.toPlainText()
    args, cwd = api.commands[0]
    assert cwd != project and not any(str(project) + ":" in a for a in args)
    assert api.commands[1][0][:3] == ["docker", "rm", "-f"]
    again = main.Panel(api)
    again.set_project(project)
    assert again.command.text() == "cat a.txt"


def test_zone_changes_conflicts_merge_and_backup(tmp_path):
    zone = load("zone-test", "zone")
    project = tmp_path / "p"
    (project / "d").mkdir(parents=True)
    for name in ("same.txt", "edit.txt", "gone.txt", "both.txt"):
        (project / name).write_text("1")
    copy = zone.create(project, tmp_path / "zones")
    assert zone.zones(project, tmp_path / "zones") == [copy] and zone.changes(copy) == []
    (copy / "edit.txt").write_text("2")
    (copy / "gone.txt").unlink()
    (copy / "d" / "new.txt").write_text("n")
    (copy / "both.txt").write_text("zone")
    (project / "both.txt").write_text("original")
    found = {name: (state, conflict) for name, state, conflict in zone.changes(copy)}
    assert found == {"edit.txt": ("modified", False), "gone.txt": ("removed", False),
                     "d/new.txt": ("added", False), "both.txt": ("modified", True)}
    assert (project / "edit.txt").read_text() == "1"                      # rien avant la fusion
    done, refused, backup = zone.merge(copy, [*found, "../dehors"])
    assert sorted(done) == ["d/new.txt", "edit.txt", "gone.txt"] and refused == ["both.txt"]
    assert not (project / "gone.txt").exists() and (backup / "edit.txt").read_text() == "1"
    assert (project / "both.txt").read_text() == "original"
    zone.delete(copy)
    assert not copy.exists() and zone.zones(project, tmp_path / "zones") == []


@pytest.mark.skipif(os.name == "nt", reason="liens symboliques")
def test_merge_never_writes_through_a_link(tmp_path):
    zone = load("zone-test", "zone")
    project, outside = tmp_path / "p", tmp_path / "dehors"
    project.mkdir()
    outside.mkdir()
    copy = zone.create(project, tmp_path / "zones")
    (copy / "d").mkdir()
    (copy / "d" / "f").write_text("x")
    (project / "d").symlink_to(outside)
    done, refused, _ = zone.merge(copy, ["d/f"], force=True)
    assert done == [] and refused == ["d/f"] and not (outside / "f").exists()


def test_zone_panel(tmp_path):
    QApplication.instance() or QApplication([])
    main = load("zone-test", "main")
    project = tmp_path / "p"
    project.mkdir()
    (project / "a").write_text("1")
    panel = main.Panel(Api(tmp_path / "data"))
    panel.set_project(project)
    panel.create()
    (panel.current() / "a").write_text("2")
    panel.compare()
    assert panel.files.count() == 1 and panel.checked() == ["a"]
    panel.merge()
    assert (project / "a").read_text() == "2" and "reporté" in panel.status.text()
    panel.delete()
    assert panel.current() is None
