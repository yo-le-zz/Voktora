from __future__ import annotations

from core import gpu


def test_enabled_then_confirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, "has_gpu", lambda _p=None: True)
    env: dict[str, str] = {}
    assert gpu.configure(tmp_path, "1", env) and env["QT_WIDGETS_RHI"] == "1"
    gpu.confirm(tmp_path)
    assert gpu.configure(tmp_path, "1", {})


def test_crash_during_init_falls_back_until_next_version(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, "has_gpu", lambda _p=None: True)
    assert gpu.configure(tmp_path, "1", {})            # jamais confirmé : plantage simulé
    assert not gpu.configure(tmp_path, "1", {})
    assert gpu.configure(tmp_path, "2", {})


def test_user_choice_and_headless_are_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, "has_gpu", lambda _p=None: True)
    assert not gpu.configure(tmp_path, "1", {"VOKTORA_GPU": "0"})
    assert not gpu.configure(tmp_path, "1", {"QT_WIDGETS_RHI": "0"})
    assert not gpu.configure(tmp_path, "1", {"QT_QPA_PLATFORM": "offscreen"})
