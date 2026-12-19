"""
Voktora — core.native
Passerelle vers l'extension Rust optionnelle `voktora_native` (dossier `native/`).

Chaque fonction a un équivalent en Python pur, utilisé quand l'extension n'est pas installée
(développement sans Rust, plateforme non prévue…) ou désactivée avec `VOKTORA_NO_NATIVE=1`.
Les deux implémentations doivent rester équivalentes : voir tests/test_native.py, qui les compare.

Pourquoi Rust ici : parcourir et copier de gros dossiers (des dizaines de milliers de petits
fichiers) est dominé par les appels système ; l'extension les parallélise sur plusieurs threads
sans GIL, ce que Python ne sait pas faire.
"""

from __future__ import annotations

import hashlib
import os
import threading
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path

from . import constants

try:                                    # pragma: no cover - dépend de l'environnement de build
    if os.environ.get("VOKTORA_NO_NATIVE") == "1":
        raise ImportError("extension native désactivée par VOKTORA_NO_NATIVE=1")
    import voktora_native as _native
except ImportError:                     # pragma: no cover
    _native = None

BytesCallback = Callable[[int, str], None]
CancelCheck = Callable[[], bool]


def native_available() -> bool:
    return _native is not None


def native_backend() -> str:
    """« rust » si l'extension est chargée, sinon « python »."""
    return "rust" if _native is not None else "python"


def native_version() -> str:
    return _native.version() if _native is not None else ""


# ──────────────────────────────────────────────
# PARCOURS
# ──────────────────────────────────────────────

def tree_size_python(folder: Path | str) -> tuple[int, int]:
    """(nombre de fichiers, taille totale en octets) d'un dossier, liens non suivis."""
    count = total = 0
    stack = [os.fspath(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            # Lien vers un dossier : ignoré ; lien vers un fichier : compté, taille 0.
                            if not entry.is_dir():
                                count += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            count += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        count += 1
        except OSError:
            continue
    return count, total


def tree_size(folder: Path | str) -> tuple[int, int]:
    if _native is not None:
        return _native.scan_tree(os.fspath(folder))
    return tree_size_python(folder)


# ──────────────────────────────────────────────
# COPIE
# ──────────────────────────────────────────────

def copy_tree_native(src: Path, dst: Path, on_bytes: BytesCallback | None = None,
                     cancel: CancelCheck | None = None, threads: int = 0) -> tuple[int, int] | None:
    """Copie parallèle (Rust). Retourne None si l'extension est absente : l'appelant copie alors en Python.

    `on_bytes(octets_ajoutés, nom)` est appelé depuis le thread appelant ; si `cancel()` est vrai,
    OperationCancelled est levée (l'extension arrête proprement ses threads).
    """
    if _native is None:
        return None
    done = 0

    def callback(total: int, name: str) -> bool:
        nonlocal done
        if on_bytes is not None and total > done:
            on_bytes(total - done, name)
        done = total
        if cancel is not None and cancel():
            raise constants.OperationCancelled("Opération annulée.")
        return True

    result = _native.copy_tree(os.fspath(src), os.fspath(dst), callback, threads)
    if result is None:                  # pragma: no cover - le callback lève déjà OperationCancelled
        raise constants.OperationCancelled("Opération annulée.")
    return result


def disk_usage_python(folder: Path | str) -> tuple[int, int]:
    """(octets réellement occupés sur le disque, nombre de fichiers) ; aucun lien symbolique n'est suivi."""
    total = files = 0
    stack = [os.fspath(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            st = entry.stat(follow_symlinks=False)
                            blocks = getattr(st, "st_blocks", None)
                            total += blocks * 512 if blocks is not None else st.st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files


def disk_usage(folder: Path | str) -> tuple[int, int]:
    """Comme `disk_usage_python`, en parallèle avec l'extension Rust (crate vk-fs)."""
    if _native is not None and hasattr(_native, "disk_usage"):
        return _native.disk_usage(os.fspath(folder))
    return disk_usage_python(folder)


# ──────────────────────────────────────────────
# HACHAGE
# ──────────────────────────────────────────────

def sha256_available() -> bool:
    return _native is not None and hasattr(_native, "sha256_files")


def sha256_files(paths: Sequence[Path | str], cancel: CancelCheck | None = None,
                 progress: Callable[[int, int], None] | None = None) -> list[str | None]:
    """SHA-256 hexadécimal (identique à `hashlib.sha256`) de chaque fichier ; None pour un fichier illisible.

    Lève InterruptedError si `cancel()` renvoie vrai. Sans l'extension : hachage séquentiel en Python.
    """
    names = [os.fspath(p) for p in paths]
    if sha256_available():
        return _native.sha256_files(names, cancel, progress)
    out: list[str | None] = []
    for index, name in enumerate(names, 1):
        if cancel and cancel():
            raise InterruptedError("annulé")
        try:
            digest = hashlib.sha256()
            with open(name, "rb") as handle:
                while block := handle.read(1024 * 1024):
                    digest.update(block)
            out.append(digest.hexdigest())
        except OSError:
            out.append(None)
        if progress:
            progress(index, len(names))
    return out

def _crc32_one(path: str) -> int | None:
    try:
        crc = 0
        with open(path, "rb") as handle:
            while block := handle.read(1024 * 1024):
                crc = zlib.crc32(block, crc)
        return crc
    except OSError:
        return None


def crc32_files(paths: Sequence[Path | str], threads: int = 0) -> list[int | None]:
    """CRC32 (identique à `zlib.crc32`) de chaque fichier ; None pour un fichier illisible.

    Sans l'extension, les gros lots sont répartis sur plusieurs processus (voir core.parallel).
    """
    names = [os.fspath(p) for p in paths]
    if _native is not None:
        return _native.crc32_files(names, threads)
    from . import parallel
    return parallel.process_map(_crc32_one, names, workers=threads or None, min_items=64)



# ──────────────────────────────────────────────
# RECHERCHE
# ──────────────────────────────────────────────

def search_tree(root: Path | str, query: str, skip: set[str], limit: int, content: bool, max_file: int,
                cancel: CancelCheck | None = None) -> list[tuple[str, int, str]] | None:
    """(chemin relatif, ligne — 0 = nom de fichier —, texte). None sans l'extension : l'appelant cherche en Python."""
    if _native is None or not hasattr(_native, "search_tree"):
        return None
    return _native.search_tree(os.fspath(root), query, sorted(skip), max(0, limit), content, max_file, cancel)


def index_available() -> bool:
    return _native is not None and hasattr(_native, "index_search")


def _index_file(root: Path | str) -> Path:
    from . import paths
    # même nom que `vk_index::index_file_name` : CRC32 du chemin
    name = f"{zlib.crc32(os.fspath(root).encode('utf-8', 'surrogateescape')):08x}.vkidx"
    return paths.get_data_dir() / "cache" / "index" / name


_building: set[str] = set()
_building_lock = threading.Lock()


def _build_in_background(root: str, index_path: Path, skip: set[str]) -> None:
    with _building_lock:
        if root in _building:
            return
        _building.add(root)

    def work() -> None:
        try:
            _native.index_refresh(os.fspath(index_path), root, sorted(skip))
        except Exception:                                  # noqa: BLE001 — sans index, on cherche simplement sans lui
            pass
        finally:
            with _building_lock:
                _building.discard(root)

    threading.Thread(target=work, name="voktora-index", daemon=True).start()


def index_ready(root: Path | str) -> bool:
    return index_available() and _index_file(root).exists()


def index_search(root: Path | str, query: str, skip: set[str], limit: int, content: bool, max_file: int,
                 cancel: CancelCheck | None = None, wait_for_build: bool = True) -> list[tuple[str, int, str]] | None:
    """Comme `search_tree`, avec un index persistant (filtres de trigrammes) : la recherche de contenu ne relit que les
    fichiers qui peuvent correspondre. Résultat identique. None sans l'extension, ou — si `wait_for_build` est faux —
    tant que l'index n'existe pas (sa construction démarre alors en arrière-plan) : l'appelant utilise `search_tree`."""
    if not index_available():
        return None
    index_path = _index_file(root)
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return None
    if not wait_for_build and not index_path.exists():
        _build_in_background(os.fspath(root), index_path, skip)
        return None
    return _native.index_search(os.fspath(index_path), os.fspath(root), query, sorted(skip), max(0, limit), content,
                                max_file, cancel)


def watcher_available() -> bool:
    return _native is not None and hasattr(_native, "Watcher")


def make_watcher(paths: Sequence[Path | str], callback: Callable[[list[str]], None], debounce_ms: int = 400):
    """Surveillance non récursive de dossiers ; `callback(dossiers)` est appelé depuis un thread, après `debounce_ms`
    de calme. None sans l'extension (ou si un dossier est inaccessible)."""
    if not watcher_available():
        return None
    try:
        return _native.Watcher([os.fspath(p) for p in paths], callback, debounce_ms)
    except OSError:
        return None

