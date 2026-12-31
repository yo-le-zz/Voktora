"""CI en local : lecture des workflows, script produit, isolement, exécution simulée et fenêtre."""

from __future__ import annotations

import os
import shutil
import subprocess

import ci_local
import pytest
from PySide6.QtWidgets import QApplication

WORKFLOW = """
name: ci
on: push
env: {GLOBAL: "1"}
jobs:
  test:
    runs-on: ubuntu-latest
    strategy: {matrix: {python: ["3.12", "3.13"]}}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "${{ matrix.python }}"}
      - name: tests
        run: echo "py ${{ matrix.python }} ${{ secrets.TOKEN }}"
      - uses: someone/thing@main
      - if: github.ref == 'refs/heads/main'
        run: echo deploy
  after:
    needs: test
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps: [{run: echo after}]
  win:
    runs-on: windows-latest
    steps: [{run: dir}]
"""


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "p" / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_text(WORKFLOW)
    return tmp_path / "p"


def test_plan_translates_and_explains_what_is_missing(project):
    plan = ci_local.load(project)
    assert [(j.title, j.image) for j in plan.jobs] == [
        ("test (3.12)", "python:3.12-bookworm"), ("test (3.13)", "python:3.13-bookworm"),
        ("after", "ubuntu:24.04"), ("win", "")]
    text = " ".join(plan.problems)
    for expected in ("secret non fourni", "suit une branche", "non rejouée", "non émulable", "timeout-minutes"):
        assert expected in text
    steps = plan.jobs[0].steps
    assert 'echo "py 3.12 "' in steps[2].script and not steps[4].script and "sautée" in steps[4].note


def test_a_second_toolchain_is_installed_inside_the_container(tmp_path):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_text("jobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n"
                                   "      - uses: actions/setup-python@v5\n      - uses: dtolnay/rust-toolchain@stable\n"
                                   "      - uses: actions/setup-go@v5\n")
    job = ci_local.load(tmp_path).jobs[0]
    assert job.image.startswith("python:") and "rustup" in job.steps[1].script and not job.steps[2].script


def test_broken_or_missing_workflows(tmp_path):
    assert "Aucun workflow" in ci_local.load(tmp_path).problems[0]
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "bad.yml").write_text("jobs: [")
    (folder / "odd.yml").write_text("jobs:\n  x:\n    runs-on: ubuntu-latest\n    container: --privileged\n    steps: []\n")
    plan = ci_local.load(tmp_path)
    assert any("illisible" in p for p in plan.problems) and plan.jobs[0].image == ""


def test_docker_command_exposes_only_the_copy(project, tmp_path):
    job = ci_local.load(project).jobs[0]
    args = ci_local.command(job, tmp_path / "work", "n", network=False)
    assert args.count("-v") == 1 and args[args.index("-v") + 1] == f"{tmp_path / 'work'}:/work"
    assert "--network" in args and "--privileged" not in args and "GLOBAL=1" in args


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="bash requis")
def test_generated_script_stops_at_the_failing_step(tmp_path):
    job = ci_local.Job("j", "j", "ubuntu:24.04", [
        ci_local.Step("un", "echo A $V", env={"V": "x y"}), ci_local.Step("mou", "false", soft=True),
        ci_local.Step("deux", "false"), ci_local.Step("trois", "echo jamais")])
    script = ci_local.script_of(job).replace("/work", str(tmp_path))
    done = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True, check=False)
    assert "A x y" in done.stdout and f"{ci_local.MARK}-failed 2" in done.stdout and "jamais" not in done.stdout


def fake_runner(failing: str):
    def run(args, script, on_line, cancelled):
        on_line(f"{ci_local.MARK} 2" if "echo" in script and "py " in script else f"{ci_local.MARK} 0")
        if failing in script:
            on_line(f"{ci_local.MARK}-failed 2")
            return 1
        return 0
    return run


def test_run_respects_dependencies_and_uses_a_copy(project):
    plan = ci_local.load(project)
    results = ci_local.run(project, plan, runner=fake_runner("py 3.13"))
    by_name = {r.job: r for r in results}
    assert by_name["test (3.12)"].ok and by_name["test (3.13)"].ok is False
    assert by_name["test (3.13)"].failed_step == "tests" and by_name["after"].ok is None and by_name["win"].ok is None


def test_dialog_runs_only_after_confirmation(project, monkeypatch):
    from ui_dialogs.ci_dialog import CiDialog
    QApplication.instance() or QApplication([])
    off = CiDialog(project, available=lambda: "Docker n'est pas installé.")
    assert not off.start.isEnabled() and "Docker" in off.status.text() and off.tree.topLevelItemCount() == 4
    dialog = CiDialog(project, runner=fake_runner("py 3.13"), available=lambda: "")
    monkeypatch.setattr(dialog, "confirmed", lambda: False)
    dialog.execute()
    assert not dialog.log.toPlainText()
    monkeypatch.setattr(dialog, "confirmed", lambda: True)
    dialog.start.click()
    assert "en échec" in dialog.status.text() and "▶" in dialog.log.toPlainText()
