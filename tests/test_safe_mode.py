"""Mode sécurisé : automatique après deux arrêts anormaux, levé par un arrêt normal."""

from __future__ import annotations

import pytest
from core import safe_mode


@pytest.fixture(autouse=True)
def _clean():
    safe_mode.reset()
    yield
    safe_mode.reset()


def _launch(tmp_path, argv=(), env=None, clean_exit=False):
    active = safe_mode.begin(tmp_path, list(argv), env or {})
    if clean_exit:
        safe_mode.mark_clean()
    return active


def test_normal_launches_never_activate(tmp_path):
    for _ in range(4):
        assert not _launch(tmp_path, clean_exit=True)


def test_two_crashes_in_a_row_activate_it(tmp_path):
    assert not _launch(tmp_path)           # 1er lancement, plante (témoin jamais retiré)
    assert not _launch(tmp_path)           # 2e lancement : 1 arrêt anormal vu
    assert _launch(tmp_path)               # 3e lancement : 2 arrêts anormaux → mode sécurisé
    assert safe_mode.active() and "arrêts anormaux" in safe_mode.reason()


def test_clean_exit_in_safe_mode_restores_normal_start(tmp_path):
    for _ in range(3):
        _launch(tmp_path)
    assert safe_mode.active()
    safe_mode.mark_clean()
    assert not _launch(tmp_path)


def test_a_clean_exit_resets_the_count(tmp_path):
    _launch(tmp_path)
    _launch(tmp_path, clean_exit=True)
    _launch(tmp_path)
    assert not _launch(tmp_path)


@pytest.mark.parametrize("argv,env", [(["--safe-mode"], {}), ([], {"VOKTORA_SAFE_MODE": "1"})])
def test_explicit_request(tmp_path, argv, env):
    assert _launch(tmp_path, argv, env) and safe_mode.reason() == "demandé"


def test_corrupted_state_is_tolerated(tmp_path):
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "launch-state.json").write_text("{cassé")
    assert not _launch(tmp_path)
