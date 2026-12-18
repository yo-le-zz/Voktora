"""
Voktora — sync.store
Magasin LOCAL de la synchronisation : expose à l'engine (et au serveur) les « espaces » de cette machine.

  cfg                 réglages et métadonnées, découpés en « feuilles » JSON (une valeur = un élément) ;
  p:<projet>          fichiers d'un projet ;
  x:plugin_settings   réglages des plugins.

Chaque élément a une empreinte SHA-256 : c'est ce que l'engine compare. Sécurité : chemins validés (pas de
« .. », pas de lien symbolique suivi, pas de sortie du dossier du projet), `.git/config` et `.git/hooks`
jamais synchronisés (ils peuvent exécuter des commandes), écritures atomiques, suppressions → corbeille.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple, Protocol

import diskusage
from core import native

from . import secure, transfer
from .settings import SyncSettings

PART_SUFFIX = ".voktora-sync-part"
TRASH_DAYS = 30
CFG = "cfg"
# Réglages jamais synchronisés : propres à la machine ou secrets.
APP_CONFIG_LOCAL_ONLY = {"window_geometry", "splitter_states", "github_client_id", "auth_method",
                        "marketplace"}      # clés de confiance du marketplace : jamais poussées par un pair (1.1.5)
SECRET_WORDS = ("token", "secret", "password", "passwd", "credential", "api_key", "apikey")
META_LOCAL_FIELDS = {"path", "drive", "name"}
# Dossiers « extras » synchronisés (espace `x:<nom>`) et la catégorie qui les active.
EXTRA_CATEGORY = {"plugin_settings": "plugin_settings", "themes": "themes", "profiles": "profiles"}
AI_KEYS = ("ai", "ai_agent")                     # réglages IA : synchronisés SANS clés d'API
ACCOUNT_FIELDS = ("login", "name", "name_custom", "avatar_url")
_GIT_LOCAL = {"config", "config.worktree", "hooks", "index.lock", "gc.pid"}


def is_git_sensitive(rel: str) -> bool:
    """Fichier Git capable d'exécuter des commandes (hooks, config) : jamais lu ni écrit par la synchronisation.
    Vaut à toute profondeur (dépôts imbriqués, sous-modules, worktrees) et quelle que soit la casse."""
    # Windows ignore les points et espaces finaux, connaît le nom court « git~1 » ; macOS ignore la casse.
    parts = [p.rstrip(". ").casefold() for p in rel.split("/")]
    for index, part in enumerate(parts):
        if part not in (".git", "git~1"):
            continue
        rest = parts[index + 1:]
        if rest and rest[0] in _GIT_LOCAL:
            return True
        if rest and rest[0] in ("modules", "worktrees") and (
                "hooks" in rest[2:] or rest[-1] in ("config", "config.worktree")):
            return True
    return False


class Entry(NamedTuple):
    sha: str
    size: int
    mode: int = 0


class ConfigIO(Protocol):
    def load(self) -> dict: ...
    def save(self, cfg: dict) -> None: ...
    def projects_root(self) -> Path: ...


def _strip_ai_keys(ai):
    """Copie de la config IA sans aucune clé d'API (elles restent propres à chaque PC)."""
    if not isinstance(ai, dict):
        return ai
    out = json.loads(json.dumps(ai))
    for provider in out.get("providers") or []:
        if isinstance(provider, dict):
            provider["api_key"] = ""
    return out


def _merge_ai(local, incoming):
    """Config IA reçue + clés d'API déjà présentes ici (par identifiant de fournisseur)."""
    if not isinstance(incoming, dict):
        return incoming
    keys = {p.get("id"): p.get("api_key", "") for p in (local or {}).get("providers", []) if isinstance(p, dict)}
    merged = json.loads(json.dumps(incoming))
    for provider in merged.get("providers") or []:
        if isinstance(provider, dict):
            provider["api_key"] = keys.get(provider.get("id"), "") or ""
    return merged


def _ignored(patterns: list[str], rel: str, name: str) -> bool:
    import fnmatch
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) or rel.startswith(p + "/") for p in patterns)


class SyncPathError(ValueError):
    """Chemin refusé (tentative de sortie du dossier, composant interdit…)."""


def clean_rel(rel: str) -> str:
    if not rel or "\\" in rel or "\0" in rel or rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise SyncPathError(f"Chemin refusé : {rel!r}")
    parts = PurePosixPath(rel).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise SyncPathError(f"Chemin refusé : {rel!r}")
    joined = "/".join(parts)
    if is_git_sensitive(joined):
        raise SyncPathError(f"Fichier refusé : {rel}")
    return joined


def is_secret_key(key: str) -> bool:
    return any(w in key.lower() for w in SECRET_WORDS)


def _json_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LocalStore:
    def __init__(self, settings: SyncSettings, config_io: ConfigIO, state_dir: Path,
                 extras: dict[str, Path] | None = None, trash_dir: Path | None = None):
        self.settings = settings
        self.config_io = config_io
        self.state_dir = Path(state_dir)
        self.extras = dict(extras or {})
        self.trash_dir = Path(trash_dir) if trash_dir else self.state_dir / "trash"
        self._cache: dict[str, list] | None = None
        self._cache_lock = threading.RLock()
        self._journal_lock = threading.Lock()
        self.throttle = 0.0           # pause (s) après chaque bloc lu : ménage les PC peu puissants
        self._cache_dirty = False
        self._cache_saved = 0.0
        self._cfg: dict | None = None            # configuration en cours de modification (voir commit)

    # ── espaces ──────────────────────────────────────────────────────────────

    def projects(self) -> dict[str, Path]:
        out = {}
        for entry in self.config_io.load().get("projects", []):
            if isinstance(entry, dict) and entry.get("path"):
                out[str(entry.get("name") or Path(entry["path"]).name)] = Path(entry["path"])
        return out

    # ── journal des fichiers partiels ────────────────────────────────────────
    # Chaque `.part` est noté AVANT d'être écrit : le nettoyage ne lit que ce journal au lieu de parcourir
    # tout le dossier des projets (ce parcours figeait l'application à la fermeture).

    @property
    def _journal(self) -> Path:
        return self.state_dir / "partials.journal"

    def _track_partial(self, path: Path) -> None:
        with self._journal_lock:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with open(self._journal, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(str(path)) + "\n")

    def sweep_partials(self, max_age: float = 3600.0) -> int:
        """Parcours COMPLET (restes d'anciennes versions, journal perdu) : long, jamais sur le thread d'interface."""
        removed, now = self.purge_partials(max_age), time.time()
        try:
            roots = [self.config_io.projects_root(), *self.extras.values()]
        except OSError:
            return removed
        for root in roots:
            for path in Path(root).rglob(f"*{PART_SUFFIX}") if Path(root).is_dir() else []:
                with contextlib.suppress(OSError):
                    if now - path.lstat().st_mtime > max_age:
                        path.unlink()
                        removed += 1
        return removed

    def purge_partials(self, max_age: float = 3600.0) -> int:
        """Supprime les fichiers `.part` notés au journal et plus vieux que `max_age` secondes (rapide)."""
        removed, now, kept = 0, time.time(), []
        with self._journal_lock:
            try:
                lines = self._journal.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            for line in dict.fromkeys(lines):
                try:
                    path = Path(json.loads(line))
                    # jamais autre chose qu'un de nos fichiers partiels, même si le journal est altéré
                    if not path.name.endswith(PART_SUFFIX):
                        continue
                    if now - path.lstat().st_mtime > max_age:
                        path.unlink()
                        removed += 1
                    else:
                        kept.append(line)
                except (OSError, ValueError, TypeError):
                    continue
            with contextlib.suppress(OSError):
                self._journal.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
        return removed

    def projects_root_has(self, name: str) -> bool:
        return (self.config_io.projects_root() / name).is_dir()

    def spaces(self) -> list[str]:
        s = self.settings
        spaces = []
        if any(s.category(c) for c in ("config", "quick_actions", "categories", "projects_meta")):
            spaces.append(CFG)
        if s.category("project_files"):
            spaces += [f"p:{n}" for n in sorted(self.projects()) if s.project_selected(n)]
        for extra in sorted(self.extras):
            if s.category(EXTRA_CATEGORY.get(extra, extra)):
                spaces.append(f"x:{extra}")
        return spaces

    def _root(self, space: str, create: bool = False) -> Path:
        if space.startswith("x:"):
            name = space[2:]
            if name not in self.extras:
                raise SyncPathError(f"Espace inconnu : {space}")
            return self.extras[name]
        if not space.startswith("p:"):
            raise SyncPathError(f"Espace inconnu : {space}")
        name = space[2:]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise SyncPathError(f"Nom de projet refusé : {name!r}")
        known = self.projects().get(name)
        if known is not None:
            return known
        root = self.config_io.projects_root() / name
        if not create:
            if root.is_dir():            # dossier déjà reçu mais projet pas encore déclaré (synchro interrompue)
                return root
            raise SyncPathError(f"Projet inconnu : {name}")
        root.mkdir(parents=True, exist_ok=True)
        return root

    # ── manifestes ───────────────────────────────────────────────────────────

    def manifest(self, space: str, cancel=None, progress=None) -> dict[str, Entry]:
        """`progress(fichiers_lus, dossier_ou_fichier_courant)` est appelé régulièrement (≈ 2 fois par seconde)."""
        if space == CFG:
            return {rel: Entry(_sha(data), len(data)) for rel, data in self._leaves().items()}
        root = self._root(space)
        if not root.is_dir():
            return {}
        return self._scan(root, space.startswith("p:"), cancel, progress)

    def _scan(self, root: Path, is_project: bool, cancel, progress=None, stat_only: bool = False) -> dict[str, Entry]:
        """`stat_only` : aucune lecture de contenu (taille + date seulement) — sert à la vérification rapide."""
        s = self.settings
        ignore = self._ignore_patterns(root) if is_project else []
        last = [0.0]

        def tick(label: str) -> None:
            now = time.monotonic()
            if progress and now - last[0] >= 0.4:
                last[0] = now
                progress(len(result), label)

        limit = int(s["max_file_mb"]) * 1024 * 1024
        cache = self._load_cache()
        touched: set[str] = set()
        result: dict[str, Entry] = {}
        # Empreintes par lots, en parallèle (Rust) : seulement sans limitation de débit (mode économe = hachage lent voulu).
        pending: list[tuple[str, str, os.stat_result]] | None = [] if native.sha256_available() and not self.throttle else None
        stack = [root]
        while stack:
            if cancel and cancel():
                raise InterruptedError
            current = stack.pop()
            tick(current.relative_to(root).as_posix() if current != root else ".")
            try:
                with os.scandir(current) as it:
                    listing = list(it)
            except OSError:
                continue
            for entry in listing:
                try:
                    if entry.is_symlink() or entry.name.endswith(PART_SUFFIX):
                        continue
                    rel = Path(entry.path).relative_to(root).as_posix()
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name == ".git" and current == root:
                            if is_project and s["include_git"]:
                                stack.append(Path(entry.path))
                            continue
                        if is_project and not s["include_regenerable"] \
                                and ".git" not in rel.split("/") and diskusage.classify_dir(str(current), entry.name):
                            continue
                        if is_git_sensitive(rel):
                            continue
                        if ignore and _ignored(ignore, rel, entry.name):
                            continue
                        stack.append(Path(entry.path))
                        continue
                    if is_git_sensitive(rel) or s.excluded(rel) \
                            or (ignore and _ignored(ignore, rel, entry.name)):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if st.st_size > limit:
                        continue
                    if stat_only:
                        result[rel] = Entry(str(st.st_mtime_ns), st.st_size, st.st_mode & 0o111)
                        continue
                    tick(rel)
                    touched.add(entry.path)
                    if pending is not None:
                        known = self._cached_hash(entry.path, st, cache)
                        if known is None:
                            pending.append((rel, entry.path, st))
                            continue
                        result[rel] = Entry(known, st.st_size, st.st_mode & 0o111)
                        continue
                    result[rel] = Entry(self._hash_file(Path(entry.path), st, cache, lambda r=rel: tick(r)),
                                        st.st_size, st.st_mode & 0o111)
                except (OSError, ValueError):
                    continue
        if pending:
            self._hash_pending(pending, result, cache, cancel, tick)
        if not stat_only:
            self._prune_cache(str(root) + os.sep, touched)
            self._save_cache()
        return result

    @staticmethod
    def _ignore_patterns(root: Path) -> list[str]:
        """Motifs du fichier `.voktoraignore` du projet (un par ligne, `#` = commentaire, style .gitignore simplifié)."""
        try:
            text = (root / ".voktoraignore").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [ln.strip().rstrip("/") for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]

    # ── vérification rapide : empreinte d'un espace sans lire aucun contenu ──

    def signature(self, space: str, cancel=None) -> str:
        """Empreinte d'un espace : noms + tailles + dates (pas de lecture des fichiers). Identique = rien n'a bougé."""
        if space == CFG:
            entries = self.manifest(CFG)
        else:
            root = self._root(space)
            entries = self._scan(root, space.startswith("p:"), cancel, None, stat_only=True) if root.is_dir() else {}
        digest = hashlib.sha1()
        for rel in sorted(entries):
            e = entries[rel]
            digest.update(f"{rel}\0{e.sha}\0{e.size}\0{e.mode}\n".encode("utf-8", "replace"))
        return digest.hexdigest()

    def signatures(self, cancel=None) -> dict[str, str]:
        out = {}
        for space in self.spaces():
            try:
                out[space] = self.signature(space, cancel)
            except SyncPathError:
                continue
        return out

    def _prune_cache(self, prefix: str, touched: set[str]) -> None:
        """Oublie les fichiers disparus de ce dossier (le cache ne grossit pas indéfiniment : 100+ projets)."""
        with self._cache_lock:
            stale = [k for k in self._cache or {} if k.startswith(prefix) and k not in touched]
            for key in stale:
                del self._cache[key]
            if stale:
                self._cache_dirty = True

    def _load_cache(self) -> dict[str, list]:
        if self._cache is None:
            try:
                self._cache = json.loads((self.state_dir / "hashcache.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._cache = {}
        return self._cache

    def _save_cache(self, force: bool = False) -> None:
        """Écriture différée (au plus toutes les 15 s, ou sur demande) : avec des centaines de milliers de fichiers,
        réécrire le cache après chaque projet coûterait plus cher que l'analyse elle-même."""
        if self._cache is None or not self._cache_dirty:
            return
        if not force and time.monotonic() - self._cache_saved < 15:
            return
        with self._cache_lock, contextlib.suppress(OSError):
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_dir / "hashcache.json.tmp"
            tmp.write_text(json.dumps(self._cache), encoding="utf-8")
            os.replace(tmp, self.state_dir / "hashcache.json")
            self._cache_dirty = False
            self._cache_saved = time.monotonic()

    def flush_cache(self) -> None:
        self._save_cache(force=True)

    @staticmethod
    def _cached_hash(path: str, st: os.stat_result, cache: dict[str, list]) -> str | None:
        hit = cache.get(path)
        # mtime trop récent : le fichier peut encore changer dans la même fraction de seconde → pas de cache
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns and time.time_ns() - st.st_mtime_ns > 2_000_000_000:
            return hit[2]
        return None

    def _hash_pending(self, pending, result: dict[str, Entry], cache: dict[str, list], cancel, tick) -> None:
        """Hache en parallèle les fichiers dont l'empreinte n'était pas en cache."""
        def progress(done: int, total: int) -> None:
            tick(f"empreintes {done}/{total}")

        shas = native.sha256_files([path for _, path, _ in pending], cancel, progress)
        with self._cache_lock:
            for (rel, path, st), sha in zip(pending, shas, strict=True):
                if sha is None:                              # illisible : ignoré, comme une erreur de lecture
                    continue
                cache[path] = [st.st_size, st.st_mtime_ns, sha]
                result[rel] = Entry(sha, st.st_size, st.st_mode & 0o111)
            self._cache_dirty = True

    def _hash_file(self, path: Path, st: os.stat_result, cache: dict[str, list], beat=None) -> str:
        key = str(path)
        known = self._cached_hash(key, st, cache)
        if known is not None:
            return known
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while chunk := handle.read(secure.CHUNK):
                digest.update(chunk)
                if beat:
                    beat()
                if self.throttle:
                    time.sleep(self.throttle * len(chunk) / secure.CHUNK)    # proportionnel aux octets lus
        with self._cache_lock:
            cache[key] = [st.st_size, st.st_mtime_ns, digest.hexdigest()]
            self._cache_dirty = True
        return digest.hexdigest()

    # ── lecture / écriture ───────────────────────────────────────────────────

    def open_reader(self, space: str, rel: str) -> tuple[int, Iterator[bytes]]:
        rel = clean_rel(rel)
        if space == CFG:
            data = self._leaves().get(rel)
            if data is None:
                raise FileNotFoundError(rel)
            return len(data), iter([data])
        root = self._root(space)
        path = root.joinpath(*rel.split("/"))
        self._ensure_inside(root, path)
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(rel)
        size = path.stat().st_size

        def chunks() -> Iterator[bytes]:
            with open(path, "rb") as handle:
                while chunk := handle.read(secure.CHUNK):
                    yield chunk
        return size, chunks()

    # ── delta par blocs (1.1.1) ──

    def _plain_file(self, space: str, rel: str) -> Path | None:
        """Chemin d'un fichier ordinaire existant (jamais pour `cfg`), sinon None."""
        if space == CFG:
            return None
        rel = clean_rel(rel)
        root = self._root(space)
        path = root.joinpath(*rel.split("/"))
        self._ensure_inside(root, path)
        return path if path.is_file() and not path.is_symlink() else None

    def file_size(self, space: str, rel: str) -> int:
        path = self._plain_file(space, rel)
        return path.stat().st_size if path else -1

    def block_hashes(self, space: str, rel: str, cancel=None) -> tuple[int, list[str]]:
        """(taille, empreintes des blocs de 1 Mio) du fichier ; (-1, []) s'il n'existe pas."""
        path = self._plain_file(space, rel)
        if path is None:
            return -1, []
        return path.stat().st_size, transfer.block_hashes(path, self.throttle, cancel)

    def open_blocks(self, space: str, rel: str, indices: list[int]) -> Iterator[bytes]:
        path = self._plain_file(space, rel)
        if path is None:
            raise FileNotFoundError(rel)

        def chunks() -> Iterator[bytes]:
            with open(path, "rb") as handle:
                for i in indices:
                    handle.seek(i * transfer.BLOCK)
                    yield handle.read(transfer.BLOCK)
        return chunks()

    def write_delta(self, space: str, rel: str, size: int, indices: list[int], chunks: Iterable[bytes], mode: int = 0,
                    expected_sha: str = "") -> None:
        """Reconstruit le fichier : blocs `indices` reçus, les autres repris de la version actuelle ; vérifie le SHA-256."""
        old = self._plain_file(space, rel)
        if old is None:
            raise SyncPathError(f"{rel} : pas de version locale pour le delta")
        rel = clean_rel(rel)
        root = self._root(space)
        path = root.joinpath(*rel.split("/"))
        tmp = path.with_name(path.name + PART_SUFFIX)
        self._track_partial(tmp)
        wanted = set(indices)
        incoming = transfer._reslice(chunks, transfer.BLOCK)
        total_blocks = -(-size // transfer.BLOCK) if size else 0
        try:
            digest = hashlib.sha256()
            with open(old, "rb") as src, open(tmp, "wb") as dst:
                for i in range(total_blocks):
                    length = min(transfer.BLOCK, size - i * transfer.BLOCK)
                    if i in wanted:
                        block = next(incoming, b"")
                    else:
                        src.seek(i * transfer.BLOCK)
                        block = src.read(length)
                    if len(block) != length:
                        raise SyncPathError(f"{rel} : bloc {i} incomplet (delta impossible)")
                    digest.update(block)
                    dst.write(block)
            if expected_sha and digest.hexdigest() != expected_sha:
                raise SyncPathError(f"Empreinte inattendue pour {rel} (delta) : transfert complet nécessaire")
            if mode & 0o111:
                os.chmod(tmp, 0o755)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()

    def write(self, space: str, rel: str, chunks: Iterable[bytes], mode: int = 0, mtime: float | None = None,
              expected_sha: str = "") -> None:
        rel = clean_rel(rel)
        if space == CFG:
            data = b"".join(chunks)
            if expected_sha and _sha(data) != expected_sha:
                raise SyncPathError(f"Empreinte inattendue pour {rel} (modifié pendant le transfert ?)")
            self._cfg_set(rel, json.loads(data.decode("utf-8")))
            return
        root = self._root(space, create=True)
        path = root.joinpath(*rel.split("/"))
        self._ensure_inside(root, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_inside(root, path)
        tmp = path.with_name(path.name + PART_SUFFIX)
        self._track_partial(tmp)
        try:
            digest = hashlib.sha256()
            with open(tmp, "wb") as handle:
                for chunk in chunks:
                    digest.update(chunk)
                    handle.write(chunk)
            if expected_sha and digest.hexdigest() != expected_sha:
                raise SyncPathError(f"Empreinte inattendue pour {rel} (modifié pendant le transfert ?)")
            if mode & 0o111:
                os.chmod(tmp, 0o755)
            if mtime:
                os.utime(tmp, (mtime, mtime))
            if path.is_symlink() or path.is_dir():
                raise SyncPathError(f"Cible invalide : {rel}")
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()

    def delete(self, space: str, rel: str) -> None:
        rel = clean_rel(rel)
        if space == CFG:
            self._cfg_set(rel, None, delete=True)
            return
        root = self._root(space)
        path = root.joinpath(*rel.split("/"))
        self._ensure_inside(root, path)
        if not path.exists() and not path.is_symlink():
            return
        dest = self.trash_dir / space.replace(":", "_") / time.strftime("%Y%m%d-%H%M%S") / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))
        parent = path.parent
        while parent != root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    def commit(self, space: str) -> None:
        """Termine l'écriture d'un espace (la configuration est enregistrée une seule fois)."""
        if space == CFG and self._cfg is not None:
            self.config_io.save(self._cfg)
            self._cfg = None

    def purge_trash(self, days: int = TRASH_DAYS) -> int:
        removed = 0
        limit = time.time() - days * 86400
        if self.trash_dir.is_dir():
            for stamp in self.trash_dir.glob("*/*"):
                with contextlib.suppress(OSError):
                    if stamp.stat().st_mtime < limit:
                        shutil.rmtree(stamp, ignore_errors=True)
                        removed += 1
        return removed

    @staticmethod
    def _ensure_inside(root: Path, path: Path) -> None:
        try:
            real_root = root.resolve()
            probe = path
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            if not probe.resolve().is_relative_to(real_root):
                raise SyncPathError(f"Chemin hors du dossier : {path}")
        except OSError as exc:
            raise SyncPathError(str(exc)) from exc

    # ── configuration en feuilles ────────────────────────────────────────────

    def _leaves(self) -> dict[str, bytes]:
        cfg = self._cfg if self._cfg is not None else self.config_io.load()
        s = self.settings
        out: dict[str, bytes] = {}
        for key, value in (cfg.get("app_config") or {}).items():
            if key in APP_CONFIG_LOCAL_ONLY or is_secret_key(key):
                continue
            if key in AI_KEYS:
                if not s.category("ai_providers"):
                    continue
                value = _strip_ai_keys(value) if key == "ai" else value
            elif key == "quick_apps":
                if not s.category("quick_actions"):
                    continue
            elif not s.category("config"):
                continue
            out[f"app_config/{key}"] = _json_bytes(value)
        if s.category("accounts"):
            gh = cfg.get("github_account") or {}
            if gh.get("login"):
                out["account/github"] = _json_bytes({k: gh.get(k) for k in ACCOUNT_FIELDS})
            for acc in cfg.get("forge_accounts") or []:
                if isinstance(acc, dict) and acc.get("host") and acc.get("login"):
                    out[f"account/forge/{acc['host']}__{acc['login']}"] = _json_bytes(
                        {k: acc.get(k) for k in ("kind", "host", "login", "label", "name")})
        if s.category("categories"):
            out["categories"] = _json_bytes(cfg.get("categories", []))
            out["custom_statuses"] = _json_bytes(cfg.get("custom_statuses", {}))
        if s.category("projects_meta"):
            for entry in cfg.get("projects", []):
                if not isinstance(entry, dict) or not entry.get("path"):
                    continue
                name = str(entry.get("name") or Path(entry["path"]).name)
                if not s.project_selected(name):
                    continue
                out[f"meta/{name}/name"] = _json_bytes(name)          # existence du projet, même sans autre champ
                for field, value in entry.items():
                    if field not in META_LOCAL_FIELDS and field != "name" and not is_secret_key(field):
                        out[f"meta/{name}/{field}"] = _json_bytes(value)
        return out

    @staticmethod
    def _account_set(cfg: dict, parts: list[str], value, delete: bool) -> None:
        """Identité des comptes uniquement : jamais de jeton, jamais de suppression de compte à distance."""
        if delete or not isinstance(value, dict):
            return
        if parts == ["account", "github"]:
            acc = cfg.setdefault("github_account", {})
            if acc.get("token_encrypted") and acc.get("login") and acc["login"] != value.get("login"):
                return                                           # ce PC est connecté à un AUTRE compte : on n'y touche pas
            for k in ACCOUNT_FIELDS:
                if k in value:
                    acc[k] = value[k]
            acc["login_seen"] = acc.get("login")
        elif len(parts) == 3 and parts[1] == "forge":
            accounts = cfg.setdefault("forge_accounts", [])
            host, login = str(value.get("host", "")), str(value.get("login", ""))
            if not host or not login:
                return
            mine = next((a for a in accounts if a.get("host") == host and a.get("login") == login), None)
            if mine is None:
                import uuid
                mine = {"id": uuid.uuid4().hex[:12], "kind": value.get("kind", ""), "host": host, "login": login,
                        "token_encrypted": ""}                   # à reconnecter sur ce PC : le jeton ne voyage jamais
                accounts.append(mine)
            for k in ("label", "name", "kind"):
                if value.get(k):
                    mine[k] = value[k]

    def _cfg_set(self, rel: str, value, delete: bool = False) -> None:
        if self._cfg is None:
            self._cfg = self.config_io.load()
        cfg = self._cfg
        parts = rel.split("/")
        if parts[0] == "app_config" and len(parts) == 2:
            if parts[1] in APP_CONFIG_LOCAL_ONLY or is_secret_key(parts[1]):
                raise SyncPathError(f"Réglage refusé : {rel}")
            app = cfg.setdefault("app_config", {})
            if delete:
                app.pop(parts[1], None)
            elif parts[1] == "ai":
                app["ai"] = _merge_ai(app.get("ai"), value)     # les clés d'API de CE PC sont conservées
            else:
                app[parts[1]] = value
        elif parts[0] == "account":
            self._account_set(cfg, parts, value, delete)
        elif rel in ("categories", "custom_statuses"):
            if not delete:
                cfg[rel] = value
        elif parts[0] == "meta" and len(parts) == 3:
            _, name, field = parts
            if (field in META_LOCAL_FIELDS and field != "name") or is_secret_key(field):
                raise SyncPathError(f"Champ refusé : {rel}")
            entry = next((e for e in cfg.setdefault("projects", [])
                          if isinstance(e, dict) and str(e.get("name") or Path(e.get("path", "")).name) == name), None)
            if entry is None:
                if delete or name in (".", "..") or not name.strip():
                    return
                folder = self.config_io.projects_root() / name
                folder.mkdir(parents=True, exist_ok=True)   # les fichiers arrivent ensuite, projet par projet
                entry = {"name": name, "path": str(folder)}
                cfg["projects"].append(entry)
            if field == "name":
                if not delete:
                    with contextlib.suppress(OSError):
                        (self.config_io.projects_root() / name).mkdir(parents=True, exist_ok=True)
                if delete and entry in cfg.get("projects", []) and not (self.projects_root_has(name)):
                    cfg["projects"].remove(entry)           # projet retiré de la liste sur l'autre PC
            elif delete:
                entry.pop(field, None)
            else:
                entry[field] = value
        else:
            raise SyncPathError(f"Élément de configuration refusé : {rel}")
