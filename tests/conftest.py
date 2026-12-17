"""
Fixtures partagées pour la suite de tests Voktora.

Le code source de Voktora (voir voktora/main.py) ajoute le dossier
`voktora/` lui-même à sys.path et importe ses modules en absolu
(`import core`, `import mc`, ...). Depuis le découpage en package,
`core` est un vrai package Python (voktora/core/__init__.py) qui délègue
dynamiquement vers ses sous-modules (config_store, paths, github_auth...)
via `__getattr__` — voir le docstring de core/__init__.py pour le détail.

Conséquence pour les tests : patcher `core.get_data_dir` (la façade) ne
suffit PAS à isoler les appels internes faits depuis l'intérieur d'un
sous-module (ex. `config_store._load_config()` appelle `get_data_dir()`
en non qualifié, résolu dans le namespace de `config_store`, pas de
`core`). Il faut donc patcher directement le sous-module PROPRIÉTAIRE
(`core.paths`, `core.config_store`, `core.github_auth`) — la façade
`core.X` reflète alors automatiquement le patch via `__getattr__`.

Isolation de base (avant même le premier test) : `theme_manager.py`
calcule `THEMES_DIR = core.get_data_dir() / "themes"` au niveau module,
donc dès son import — avant qu'aucune fixture par-test ne puisse
intervenir. Comme plusieurs fichiers de test importent `ui_dialogs` /
`ui_main` (qui importent `theme_manager` en cascade), on patche
`get_data_dir`/`get_config_path` vers un dossier temporaire de session
dès le chargement de ce conftest — avant la collecte de tout fichier de
test — pour qu'aucun import, même hors du cadre d'un test isolé
explicitement, n'écrive jamais dans le vrai dossier du projet.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "voktora"))

import core  # noqa: E402

_session_data_dir = Path(tempfile.mkdtemp(prefix="voktora-test-session-"))
core.paths.get_data_dir.cache_clear()
core.paths.get_config_path.cache_clear()
core.paths.get_data_dir = lambda: _session_data_dir
core.paths.get_config_path = lambda: _session_data_dir / core.constants.CONFIG_FILENAME


@pytest.fixture
def isolated_data_dir(tmp_path, monkeypatch):
    """Redirige core.get_data_dir()/get_config_path() vers tmp_path."""
    data_dir = tmp_path / "voktora-data"
    data_dir.mkdir()

    core.paths.get_app_dir.cache_clear()
    core.paths.get_backups_dir.cache_clear()
    monkeypatch.setattr(core.paths, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(core.paths, "get_config_path", lambda: data_dir / core.constants.CONFIG_FILENAME)
    monkeypatch.setattr(core.config_store, "_config_cache", None)
    monkeypatch.setattr(core.github_auth, "_GITHUB_SESSION", None)

    yield data_dir

    core.paths.get_app_dir.cache_clear()
    core.paths.get_backups_dir.cache_clear()


@pytest.fixture(autouse=True)
def fail_on_unhandled_qt_slot_exception(monkeypatch):
    """Une exception dans un slot Qt est seulement affichée, jamais propagée : le test
    passerait à tort. On la transforme en échec."""
    caught: list = []
    monkeypatch.setattr(sys, "excepthook", lambda exc_type, exc, tb: caught.append(exc))
    yield
    assert not caught, f"exception non gérée dans un slot/callback Qt : {caught[0]!r}"


@pytest.fixture(autouse=True)
def no_trusted_keys_by_default(request, monkeypatch):
    """Les tests du marketplace servent un index non signé : la clé de confiance du dépôt (trusted_keys.json) est ignorée,
    sauf dans test_signing.py qui teste justement la signature."""
    if request.module.__name__.endswith("test_signing"):
        yield
        return
    import signing
    monkeypatch.setattr(signing, "load_keys_file", lambda path=None: [])
    yield


def pytest_ignore_collect(collection_path, config):
    """Fichiers de test restés d'un ancien plugin supprimé du marketplace (une copie écrasée par-dessus ne les retire pas)."""
    from pathlib import Path
    name = Path(str(collection_path)).name
    if name.startswith("test_plugin_") and name.endswith(".py"):
        slug = name[len("test_plugin_"):-3].replace("_", "-")
        root = Path(__file__).resolve().parents[1] / "marketplace" / "plugins"
        if slug in ("project-counter", "quick-note", "ui-tweaks", "json-clipboard-js", "generators-js") and not (root / slug / "main.py").is_file():
            return True
    return None


# ── Sortie du processus de test ──────────────────────────────────────────────────────────────────────────────
# Après la dernière ligne du rapport, le démontage de l'interpréteur détruit des widgets et des threads Qt dans un
# ordre indéterminé : « Segmentation fault » (code 139) ou « Aborted » (134) alors que TOUS les tests ont réussi,
# ce qui faisait échouer le CI. Le rapport (et la couverture) étant déjà écrits, on quitte directement avec le bon code.

_session_ref: list = []


def pytest_sessionfinish(session, exitstatus):          # noqa: ARG001
    _session_ref[:] = [session]


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    if not _session_ref or config.getoption("collectonly", False) or os.environ.get("VOKTORA_TEST_SOFT_EXIT"):
        return
    if "PySide6.QtWidgets" not in sys.modules:
        return
    import contextlib
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    os._exit(int(_session_ref[0].exitstatus))
