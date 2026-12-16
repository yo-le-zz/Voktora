"""Migration macOS vers Apple Silicon : choix du paquet et workflow."""

from __future__ import annotations

from pathlib import Path

import pytest
import self_update
import update_install as ui

ROOT = Path(__file__).resolve().parents[1]
ASSETS = {"Voktora_1.1.8_x86_64.dmg": {}, "Voktora_1.1.8_arm64.dmg": {}}


@pytest.mark.parametrize("arch,expected", [("aarch64", "arm64"), ("x86_64", "x86_64")])
def test_each_mac_gets_its_own_dmg(monkeypatch, arch, expected):
    monkeypatch.setattr(ui, "machine_arch", lambda: arch)
    monkeypatch.setattr(ui, "preferred_kinds", lambda *_: ["dmg"])
    release = self_update.Release.__new__(self_update.Release)
    object.__setattr__(release, "assets", ASSETS)
    assert self_update.pick_asset(release) == f"Voktora_1.1.8_{expected}.dmg"


def test_rosetta_process_migrates_to_native(monkeypatch):
    monkeypatch.setattr(ui.sys, "platform", "darwin")
    monkeypatch.setattr(ui.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(ui, "_translated_by_rosetta", lambda: True)
    assert ui.machine_arch() == "aarch64"


def test_workflow_builds_arm64_and_retires_intel():
    text = (ROOT / ".github/workflows/build-release.yml").read_text(encoding="utf-8")
    assert "vars.MACOS_ARM_RUNNER || 'macos-15'" in text and "20271101" in text
    assert "needs: [version, release, macos-arm64]" in text      # la release n'attend pas l'arm64
    assert "codesign --force" in (ROOT / "Installers/macOS installer/build_dmg.sh").read_text(encoding="utf-8")
