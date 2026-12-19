"""
Voktora — core.watcher
Surveillance des projets : la racine de chaque projet et son dossier `.git` (HEAD, index, refs), sans récursivité.

Deux surveillances par projet suffisent à voir les commits, changements de branche, ajouts et suppressions à la
racine, sans épuiser les « inotify watches » du système avec de gros dépôts. Les modifications profondes dans
`src/…` ne sont pas vues individuellement (Git ne les enregistre dans son index qu'au moment du `git add`).

`VOKTORA_NO_WATCH=1` désactive. Sans l'extension Rust, la surveillance est simplement absente.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import native

MAX_PROJECTS = 400          # au-delà : pas de surveillance (limites système, utilité marginale)


class ProjectWatcher(QObject):
    """Émet `changed(chemin_du_projet)` dans le thread de l'interface."""

    changed = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._native = None
        self._folders: dict[str, str] = {}          # dossier surveillé → projet
        self._key: tuple[str, ...] = ()

    @staticmethod
    def enabled() -> bool:
        return native.watcher_available() and os.environ.get("VOKTORA_NO_WATCH") != "1"

    def set_projects(self, projects: Iterable[str]) -> bool:
        """Surveille ces projets (remplace la liste précédente). Renvoie True si la surveillance est active."""
        if not self.enabled():
            return False
        folders: dict[str, str] = {}
        for project in list(dict.fromkeys(projects))[:MAX_PROJECTS]:
            root = Path(project)
            if not root.is_dir():
                continue
            folders[str(root)] = str(root)
            git = root / ".git"
            if git.is_dir():
                folders[str(git)] = str(root)
        key = tuple(sorted(folders))
        if key == self._key:
            return self._native is not None
        self.close()
        self._folders, self._key = folders, key
        if not folders:
            return False
        # Un dossier devenu inaccessible entre-temps ne doit pas empêcher de surveiller les autres.
        self._native = native.make_watcher(list(folders), self._on_native)
        if self._native is None:
            for folder in list(folders):
                if self._native is None:
                    self._native = native.make_watcher([folder], self._on_native)
                elif self._native is not None:
                    with contextlib.suppress(OSError):
                        self._native.add(folder)
        return self._native is not None

    def _on_native(self, folders: list[str]) -> None:
        # Thread de surveillance : seule l'émission du signal (mise en file vers le thread de l'interface) y est faite.
        seen: set[str] = set()
        for folder in folders:
            project = self._folders.get(folder)
            if project and project not in seen:
                seen.add(project)
                self.changed.emit(project)

    def close(self) -> None:
        if self._native is not None:
            with contextlib.suppress(Exception):
                self._native.close()
            self._native = None
        self._folders, self._key = {}, ()
