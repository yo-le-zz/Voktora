"""
Voktora — core.shutdown
Arrêt borné : quoi qu'il arrive (plugin bloquant, thread réseau, pool d'exécution), le processus se termine.

Actif uniquement dans l'application réelle (`enable()` appelé par main.py) : jamais dans les tests.
"""

from __future__ import annotations

import atexit
import contextlib
import multiprocessing
import os
import sys
import threading
import time

CLOSE_DEADLINE = 8.0      # secondes entre la demande de fermeture et l'arrêt forcé
_FLUSH_GRACE = 1.5        # temps laissé aux écritures courtes en cours (historique d'usage, hooks)
_FLUSHED_PREFIXES = ("voktora-on-open",)

_enabled = False
_watchdog: threading.Timer | None = None


def enable() -> None:
    global _enabled
    _enabled = True


def is_enabled() -> bool:
    return _enabled


def _hard_exit(code: int) -> None:
    from . import safe_mode
    safe_mode.mark_clean()                  # arrêt contrôlé (même par le garde-fou) : pas un plantage
    os._exit(code)


def arm(deadline: float = CLOSE_DEADLINE) -> None:
    """Appelé quand la fermeture est acceptée : garantit la fin du processus après `deadline` secondes."""
    global _watchdog
    if not _enabled or _watchdog is not None:
        return
    _watchdog = threading.Timer(deadline, _hard_exit, args=(0,))
    _watchdog.daemon = True
    _watchdog.start()


def finalize(code: int) -> None:
    """Dernière étape de main() : exécute les nettoyages `atexit` puis quitte sans attendre les threads restants."""
    arm()
    end = time.monotonic() + _FLUSH_GRACE
    for thread in threading.enumerate():
        if thread.name.startswith(_FLUSHED_PREFIXES):
            thread.join(max(0.0, end - time.monotonic()))
    for child in multiprocessing.active_children():
        child.terminate()
    with contextlib.suppress(Exception):
        atexit._run_exitfuncs()      # mode live, moniteur développeur… (ils gèrent leurs propres erreurs)
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    _hard_exit(code)
