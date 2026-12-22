"""
Voktora — p2p.projectsync
Synchronisation d'UN projet entre deux utilisateurs, à travers un lien déjà chiffré et authentifié (`channel.Channel`).

Principe : chaque côté décide pour SA copie (stratégie de conflit personnelle) et va chercher chez l'autre ce dont il a
besoin. L'initiateur reçoit d'abord, puis le répondant. À la fin, les deux côtés recomptent leurs fichiers et ne
retiennent comme « base commune » que ce qui est identique des deux côtés.

Garanties pour vos fichiers locaux (le point le plus important) :
  • Une SAUVEGARDE est créée avant toute modification : l'état d'avant de chaque fichier touché (copie ou déplacement)
    est conservé ; la sauvegarde précédente est écrasée, sauf si la synchronisation précédente n'a pas fini (on la
    réutilise, pour ne jamais perdre l'état d'origine). `rollback()` remet tout comme avant.
  • Chaque fichier reçu est écrit dans un fichier TEMPORAIRE du même dossier, vérifié (taille + SHA-256 annoncé par
    le pair), puis remplace l'original d'un seul geste (`os.replace`) : jamais de fichier à moitié écrit en place.
  • Un fichier modifié sur votre disque pendant la synchronisation n'est PAS écrasé : il est reporté.
  • Un journal (`journal.json`) permet de savoir qu'une synchronisation n'a pas fini et de la reprendre.
  • Chemins du pair validés (pas de `..`, ni lien symbolique, ni `.git/hooks`, ni `.git/config`), tailles bornées,
    espace disque vérifié, suppressions massives soumises à confirmation.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from core import native
from sync.merge import diff3, is_text
from sync.store import SyncPathError, clean_rel

from .channel import ChannelClosed

# ── messages (types d'octet) ────────────────────────────────────────────────────────────────────────────────────
M_MANIFEST, M_READY, M_PULL_BEGIN, M_WANT, M_FILE, M_DATA, M_END, M_PULL_END, M_FINAL, M_ABORT = range(30, 40)

MANIFEST_BATCH = 2000
WANT_BATCH = 100
CHUNK = 512 * 1024
MAX_FILES = 200_000
MAX_FILE_BYTES = 512 * 1024 * 1024
MERGE_MAX = 1024 * 1024
READY_TIMEOUT = 900.0            # le temps de laisser l'utilisateur lire le plan et décider
TRUST_AFTER_NS = 2_000_000_000
CONFLICT_PATTERN = "*.conflit-*"
PART_SUFFIX = ".voktora-p2p-part"
MASS_DELETE_MIN = 20
MASS_DELETE_RATIO = 0.3

DEFAULT_IGNORE_DIRS = {".git", "node_modules", "target", ".venv", "venv", "__pycache__", "dist", "build",
                       ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".gradle", ".next", ".cache"}
DEFAULT_IGNORE_FILES = ("*" + PART_SUFFIX, CONFLICT_PATTERN, ".DS_Store", "Thumbs.db")


class SyncError(Exception):
    """Synchronisation impossible (pair incohérent, disque plein, protocole inattendu)."""


class SyncCancelled(Exception):
    """Arrêt demandé par l'utilisateur ou perte de connexion."""


class Link(Protocol):
    def send(self, kind: int, payload: bytes = b"") -> None: ...
    def recv(self, timeout: float | None = None) -> tuple[int, bytes]: ...


# ── manifeste ───────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Entry:
    sha: str
    size: int
    mtime_ns: int
    exe: bool = False


Manifest = dict[str, Entry]


class Ignore:
    """Dossiers/fichiers exclus : valeurs par défaut + `.voktoraignore` du projet (motifs fnmatch, `dossier/`)."""

    def __init__(self, root: Path):
        self.dirs = set(DEFAULT_IGNORE_DIRS)
        self.patterns = list(DEFAULT_IGNORE_FILES)
        with contextlib.suppress(OSError):
            for line in (root / ".voktoraignore").read_text(encoding="utf-8", errors="replace").splitlines()[:500]:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.endswith("/"):
                    self.dirs.add(line.rstrip("/"))
                else:
                    self.patterns.append(line)

    def skips_dir(self, name: str) -> bool:
        return name in self.dirs

    def skips_path(self, rel: str) -> bool:
        parts = rel.split("/")
        if any(p in self.dirs for p in parts[:-1]):
            return True
        return any(fnmatch.fnmatch(parts[-1], pat) or fnmatch.fnmatch(rel, pat) for pat in self.patterns)


def valid_rel(rel: object) -> str | None:
    """Chemin relatif sûr, sinon None (sert à filtrer tout ce qui vient du pair)."""
    if not isinstance(rel, str) or len(rel) > 1024 or any(ord(c) < 32 or c == "\x7f" for c in rel):
        return None
    try:
        cleaned = clean_rel(rel)
    except SyncPathError:
        return None
    if any(len(part) > 255 or part.endswith((" ", ".")) for part in cleaned.split("/")):
        return None
    return cleaned


def scan(root: Path, ignore: Ignore, cache_file: Path | None = None, max_file: int = MAX_FILE_BYTES,
         cancel: threading.Event | None = None) -> tuple[Manifest, list[str]]:
    """Manifeste du projet (sans liens symboliques, fichiers spéciaux ni exclusions) + chemins trop gros ignorés."""
    cache: dict[str, list] = {}
    if cache_file is not None:
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            cache = loaded if isinstance(loaded, dict) else {}
    found: list[tuple[str, str, os.stat_result]] = []
    too_big: list[str] = []
    stack = [""]
    now = time.time_ns()
    while stack:
        if cancel is not None and cancel.is_set():
            raise SyncCancelled("arrêt demandé")
        rel_dir = stack.pop()
        try:
            with os.scandir(root / rel_dir if rel_dir else root) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not ignore.skips_dir(entry.name):
                        stack.append(rel)
                    continue
                if not entry.is_file(follow_symlinks=False) or valid_rel(rel) is None or ignore.skips_path(rel):
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_size > max_file:
                too_big.append(rel)
                continue
            found.append((rel, entry.path, st))
            if len(found) > MAX_FILES:
                raise SyncError(f"Projet trop gros pour la synchronisation (plus de {MAX_FILES} fichiers).")
    shas: dict[str, str] = {}
    pending: list[tuple[str, str]] = []
    for rel, path, st in found:
        hit = cache.get(rel)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns and now - st.st_mtime_ns > TRUST_AFTER_NS:
            shas[rel] = hit[2]
        else:
            pending.append((rel, path))
    if pending:
        hashed = native.sha256_files([p for _, p in pending], (lambda: cancel.is_set()) if cancel else None)
        for (rel, _path), sha in zip(pending, hashed, strict=True):
            if sha is not None:
                shas[rel] = sha
    manifest: Manifest = {}
    for rel, _path, st in found:
        if rel in shas:
            manifest[rel] = Entry(shas[rel], st.st_size, st.st_mtime_ns, bool(st.st_mode & 0o111))
    if cache_file is not None:
        with contextlib.suppress(OSError):
            cache_file.write_text(json.dumps({r: [e.size, e.mtime_ns, e.sha] for r, e in manifest.items()}), encoding="utf-8")
    return manifest, too_big


# ── plan ────────────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Conflict:
    rel: str
    kind: str                       # both_modified | both_added | modified_deleted | deleted_modified
    local: Entry | None
    remote: Entry | None
    resolution: str = ""            # mine | theirs | keep_both | merge | skip


@dataclass
class Pull:
    rel: str                        # chemin chez le pair
    entry: Entry
    dest: str                       # chemin local (différent de `rel` pour une copie de conflit)
    mode: str                       # new | update | conflict_copy | merge
    fallback: str = ""              # copie de conflit si la fusion échoue


@dataclass
class Plan:
    pulls: list[Pull] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    local_count: int = 0
    needs_delete_confirmation: bool = False

    @property
    def bytes_to_receive(self) -> int:
        return sum(p.entry.size for p in self.pulls)

    @property
    def empty(self) -> bool:
        return not (self.pulls or self.deletes)

    def summary(self) -> str:
        parts = [f"{len(self.pulls)} fichier(s) à recevoir ({self.bytes_to_receive / 1_048_576:.1f} Mo)",
                 f"{len(self.deletes)} à supprimer", f"{len(self.conflicts)} conflit(s)"]
        return ", ".join(parts)


def conflict_name(rel: str, peer: str, stamp: str) -> str:
    folder, _, name = rel.rpartition("/")
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        stem, suffix = name, ""
    else:
        suffix = "." + suffix
    who = re.sub(r"[^A-Za-z0-9_-]+", "", peer)[:24] or "pair"
    new = f"{stem}.conflit-{who}-{stamp}{suffix}"
    return f"{folder}/{new}" if folder else new


def _kind(local: Entry | None, remote: Entry | None) -> str:
    if local and remote:
        return "both_modified"
    return "modified_deleted" if local else "deleted_modified"


def _resolve(strategy: str, c: Conflict, base_present: bool, decide: Callable[[Conflict], str] | None) -> str:
    local, remote = c.local, c.remote
    if strategy == "ask":
        choice = decide(c) if decide else "skip"
        return choice if choice in ("mine", "theirs", "keep_both", "merge", "newest", "skip") and choice != "ask" else "skip"
    if strategy == "newest":
        if local and remote:
            if remote.mtime_ns != local.mtime_ns:
                return "theirs" if remote.mtime_ns > local.mtime_ns else "mine"
            return "theirs" if remote.sha > local.sha else "mine"        # égalité : départage identique des deux côtés
        return "mine" if local else "theirs"                              # modifié d'un côté, supprimé de l'autre : le survivant
    return strategy


def make_plan(local: Manifest, remote: Manifest, base: dict[str, str], strategy: str, *, peer: str = "pair",
              decide: Callable[[Conflict], str] | None = None, propagate_deletes: bool = True,
              stamp: str | None = None) -> Plan:
    """Ce que MA copie doit faire (recevoir, supprimer, résoudre) d'après les deux manifestes et la base commune."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    plan = Plan(local_count=len(local))
    for rel in sorted(set(local) | set(remote)):
        lo, r, b = local.get(rel), remote.get(rel), base.get(rel)
        if (lo is None and r is None) or (lo and r and lo.sha == r.sha):
            continue
        if lo and not r:
            if b is None:
                continue                                              # nouveau chez moi : le pair viendra le chercher
            if b == lo.sha:
                if propagate_deletes:
                    plan.deletes.append(rel)                          # supprimé chez le pair, inchangé chez moi
                continue
            kind = "modified_deleted"
        elif r and not lo:
            if b is None:
                plan.pulls.append(Pull(rel, r, rel, "new"))
                continue
            if b == r.sha:
                continue                                              # supprimé chez moi, inchangé chez le pair
            kind = "deleted_modified"
        else:
            assert lo and r
            if b == lo.sha:
                plan.pulls.append(Pull(rel, r, rel, "update"))        # seul le pair a modifié
                continue
            if b == r.sha:
                continue                                              # seul moi ai modifié : le pair viendra
            kind = "both_modified" if b is not None else "both_added"
        conflict = Conflict(rel, kind, lo, r)
        conflict.resolution = _resolve(strategy, conflict, b is not None, decide)
        plan.conflicts.append(conflict)
        _apply_resolution(plan, conflict, peer, stamp)
    limit = max(MASS_DELETE_MIN, int(MASS_DELETE_RATIO * max(1, len(local))))
    plan.needs_delete_confirmation = len(plan.deletes) > limit
    return plan


def _apply_resolution(plan: Plan, c: Conflict, peer: str, stamp: str) -> None:
    res, lo, r = c.resolution, c.local, c.remote
    both = lo is not None and r is not None
    if res in ("mine", "skip"):
        return
    if res == "theirs":
        if r:
            plan.pulls.append(Pull(c.rel, r, c.rel, "update" if lo else "new"))
        elif lo:
            plan.deletes.append(c.rel)
        return
    # keep_both / merge : le survivant reste ; si les deux existent, on garde les deux versions
    if not both:
        if r:                                                          # j'ai supprimé, le pair a modifié : on restaure
            plan.pulls.append(Pull(c.rel, r, c.rel, "new"))
        return
    assert r is not None and lo is not None
    copy = conflict_name(c.rel, peer, stamp)
    if res == "merge" and lo.size <= MERGE_MAX and r.size <= MERGE_MAX:
        plan.pulls.append(Pull(c.rel, r, c.rel, "merge", fallback=copy))
    else:
        plan.pulls.append(Pull(c.rel, r, copy, "conflict_copy"))
        if res == "merge":
            c.resolution = "keep_both"


# ── état : journal, base, sauvegarde ────────────────────────────────────────────────────────────────────────────

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


class State:
    """Dossier d'état d'un partage : base commune, journal, sauvegarde, blobs de base (pour la fusion)."""

    def __init__(self, folder: Path):
        self.dir = folder
        self.dir.mkdir(parents=True, exist_ok=True)

    base_file = property(lambda self: self.dir / "base.json")
    cache_file = property(lambda self: self.dir / "cache.json")
    journal_file = property(lambda self: self.dir / "journal.json")
    backup_dir = property(lambda self: self.dir / "backup")
    blobs_dir = property(lambda self: self.dir / "blobs")

    def base(self) -> dict[str, str]:
        return {k: v for k, v in _load_json(self.base_file, {}).items() if isinstance(k, str) and isinstance(v, str)}

    def save_base(self, base: dict[str, str]) -> None:
        _atomic_write(self.base_file, json.dumps(base))

    # journal ---------------------------------------------------------------
    def journal(self) -> dict:
        return _load_json(self.journal_file, {})

    def write_journal(self, **values) -> None:
        data = {**self.journal(), **values}
        _atomic_write(self.journal_file, json.dumps(data))

    def incomplete(self) -> bool:
        return self.journal().get("status") in ("running", "interrupted")

    # blobs de base (texte ≤ MERGE_MAX) --------------------------------------
    def keep_blobs(self, root: Path, base: dict[str, str]) -> None:
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        wanted = set(base.values())
        for rel, sha in base.items():
            target = self.blobs_dir / sha
            if target.exists():
                continue
            with contextlib.suppress(OSError):
                path = root / rel
                if path.stat().st_size <= MERGE_MAX:
                    data = path.read_bytes()
                    if is_text(data) and hashlib.sha256(data).hexdigest() == sha:
                        target.write_bytes(data)
        for old in self.blobs_dir.iterdir():
            if old.name not in wanted:
                with contextlib.suppress(OSError):
                    old.unlink()

    def blob(self, sha: str | None) -> str | None:
        if not sha or not re.fullmatch(r"[0-9a-f]{64}", sha):
            return None
        with contextlib.suppress(OSError):
            return (self.blobs_dir / sha).read_text(encoding="utf-8")
        return None


class Backup:
    """État d'avant des fichiers touchés. `index.jsonl` est écrit AVANT chaque modification."""

    def __init__(self, state: State, root: Path):
        self.dir, self.root, self.state = state.backup_dir, root, state
        self._seen: set[str] = set()

    @property
    def files(self) -> Path:
        return self.dir / "files"

    @property
    def index(self) -> Path:
        return self.dir / "index.jsonl"

    def begin(self, resume: bool) -> None:
        if not resume and self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)                 # la sauvegarde précédente est écrasée
        self.files.mkdir(parents=True, exist_ok=True)
        if not (self.dir / "base.json").exists():
            _atomic_write(self.dir / "base.json", json.dumps(self.state.base()))
            _atomic_write(self.dir / "meta.json", json.dumps({"started": time.time()}))
        self._seen = set()
        for line in self._lines():
            self._seen.add(line["rel"])

    def _lines(self) -> list[dict]:
        out = []
        with contextlib.suppress(OSError):
            for line in self.index.read_text(encoding="utf-8").splitlines():
                with contextlib.suppress(ValueError, KeyError):
                    doc = json.loads(line)
                    if isinstance(doc.get("rel"), str):
                        out.append(doc)
        return out

    def preserve(self, rel: str) -> None:
        """À appeler juste avant de modifier ou supprimer `rel`."""
        if rel in self._seen:
            return
        source = self.root / rel
        existed = source.is_file() and not source.is_symlink()
        with open(self.index, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"rel": rel, "existed": existed}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._seen.add(rel)
        if existed:
            target = self.files / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                if target.exists():
                    target.unlink()
            try:
                os.link(source, target)                    # même disque : le fichier d'avant survit, sans copie
            except OSError:
                shutil.copy2(source, target)

    def count(self) -> int:
        return len(self._lines())

    def exists(self) -> bool:
        return self.index.exists() or (self.dir / "base.json").exists()

    def restore(self) -> tuple[int, int]:
        """Remet les fichiers dans leur état d'avant. Renvoie (restaurés, supprimés)."""
        restored = removed = 0
        for doc in reversed(self._lines()):
            rel = valid_rel(doc["rel"])
            if rel is None:
                continue
            target = self.root / rel
            if doc.get("existed"):
                saved = self.files / rel
                if saved.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name(f".{target.name}.restore{PART_SUFFIX}")
                    shutil.copy2(saved, tmp)
                    os.replace(tmp, target)
                    restored += 1
            elif target.is_file() and not target.is_symlink():
                target.unlink()
                removed += 1
        with contextlib.suppress(OSError, ValueError):
            self.state.save_base(json.loads((self.dir / "base.json").read_text(encoding="utf-8")))
        return restored, removed


def rollback(state: State, root: Path) -> tuple[int, int]:
    """Retour arrière complet vers l'état d'avant la dernière synchronisation. Refuse si aucune sauvegarde n'existe."""
    backup = Backup(state, root)
    if not backup.exists():
        raise SyncError("Aucune sauvegarde à restaurer.")
    result = backup.restore()
    state.write_journal(status="rolled_back", finished=time.time())
    with contextlib.suppress(OSError):
        state.cache_file.unlink()
    return result


# ── exécution ───────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Options:
    strategy: str = "ask"
    propagate_deletes: bool = True
    max_file_bytes: int = MAX_FILE_BYTES


@dataclass
class Callbacks:
    event: Callable[[str, dict], None] | None = None
    decide: Callable[[Conflict], str] | None = None
    confirm: Callable[[Plan], bool] | None = None


@dataclass
class Result:
    status: str = "error"           # synced | differences | declined | cancelled | incomplete | error
    message: str = ""
    received: int = 0
    deleted: int = 0
    conflicts: list[Conflict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)


def _send_json(link: Link, kind: int, doc) -> None:
    link.send(kind, json.dumps(doc, separators=(",", ":")).encode("utf-8"))


def _json(payload: bytes):
    try:
        return json.loads(payload)
    except ValueError as exc:
        raise SyncError("message invalide du pair") from exc


class ShareSync:
    def __init__(self, root: Path, state: State, link: Link, initiator: bool, options: Options, peer: str,
                 callbacks: Callbacks | None = None, cancel: threading.Event | None = None):
        self.root, self.state, self.link, self.initiator = Path(root), state, link, initiator
        self.options, self.peer = options, peer
        self.cb = callbacks or Callbacks()
        self.cancel = cancel or threading.Event()
        self.ignore = Ignore(self.root)
        self.backup = Backup(state, self.root)
        self.result = Result()
        self._last_flush = 0.0
        self._done = 0

    # ── utilitaires ──────────────────────────────────────────────────────────
    def _emit(self, stage: str, **info) -> None:
        if self.cb.event:
            with contextlib.suppress(Exception):
                self.cb.event(stage, info)

    def _check(self) -> None:
        if self.cancel.is_set():
            raise SyncCancelled("arrêt demandé")

    def _recv(self, *expected: int, timeout: float | None = None) -> tuple[int, bytes]:
        self._check()
        kind, payload = self.link.recv(timeout) if timeout else self.link.recv()
        if kind == M_ABORT:
            raise SyncCancelled(f"le pair a interrompu : {_json(payload).get('reason', '') if payload else ''}")
        if expected and kind not in expected:
            raise SyncError(f"message inattendu du pair ({kind})")
        return kind, payload

    def _send_manifest(self, manifest: Manifest, kind: int) -> None:
        items = [[rel, e.sha, e.size, e.mtime_ns, e.exe] for rel, e in manifest.items()]
        for i in range(0, max(len(items), 1), MANIFEST_BATCH):
            _send_json(self.link, kind, {"part": items[i:i + MANIFEST_BATCH], "last": i + MANIFEST_BATCH >= len(items)})

    def _recv_manifest(self, kind: int) -> Manifest:
        out: Manifest = {}
        while True:
            _, payload = self._recv(kind)
            doc = _json(payload)
            for item in doc.get("part", []):
                try:
                    rel, sha, size, mtime, exe = item
                except (TypeError, ValueError):
                    continue
                cleaned = valid_rel(rel)
                if (cleaned is None or self.ignore.skips_path(cleaned) or not isinstance(sha, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", sha) or type(size) is not int or size < 0
                        or type(mtime) is not int or size > self.options.max_file_bytes):
                    continue                                      # entrée du pair refusée : traitée comme absente
                out[cleaned] = Entry(sha, size, mtime, bool(exe))
                if len(out) > MAX_FILES:
                    raise SyncError("Manifeste du pair trop gros.")
            if doc.get("last"):
                return out

    # ── déroulement ──────────────────────────────────────────────────────────
    def run(self) -> Result:
        resumed = self.state.incomplete()
        try:
            self._emit("scan")
            local, too_big = scan(self.root, self.ignore, self.state.cache_file, self.options.max_file_bytes, self.cancel)
            self.result.skipped.extend(f"{p} (trop gros)" for p in too_big)
            self._emit("manifest", files=len(local))
            self._send_manifest(local, M_MANIFEST)
            remote = self._recv_manifest(M_MANIFEST)
            base = self.state.base()
            plan = make_plan(local, remote, base, self.options.strategy, peer=self.peer, decide=self.cb.decide,
                             propagate_deletes=self.options.propagate_deletes)
            self.result.conflicts = plan.conflicts
            self._emit("plan", summary=plan.summary(), plan=plan, resumed=resumed)
            go = self._confirm(plan)
            _send_json(self.link, M_READY, {"go": go})
            _, payload = self._recv(M_READY, timeout=READY_TIMEOUT)
            if not (go and _json(payload).get("go")):
                self.result.status, self.result.message = "declined", "Synchronisation refusée (par vous ou par le pair)."
                return self.result
            self._check_disk(plan)
            self.state.write_journal(status="running", started=time.time(), peer=self.peer, total=len(plan.pulls) + len(plan.deletes))
            self.backup.begin(resume=resumed)
            self._expected = local
            self._apply_deletes(plan)
            if self.initiator:
                self._pull(plan, remote)
                self._serve(local)
            else:
                self._serve(local)
                self._pull(plan, remote)
            self._finish(plan)
        except SyncCancelled as exc:
            self._interrupted("cancelled", str(exc))
        except (ChannelClosed, TimeoutError, OSError) as exc:
            self._interrupted("incomplete", f"Connexion perdue : {exc}")
        except SyncError as exc:
            self._interrupted("incomplete" if self.state.journal().get("status") == "running" else "error", str(exc))
        return self.result

    def _interrupted(self, status: str, message: str) -> None:
        started = self.state.journal().get("status") == "running"
        self.result.status = "incomplete" if started else status
        self.result.message = message
        if started:
            self.state.write_journal(status="interrupted", message=message, stopped=time.time())
            self.result.message += " La synchronisation n'est pas terminée : relancez-la pour la reprendre, ou restaurez la sauvegarde."
        with contextlib.suppress(Exception):
            _send_json(self.link, M_ABORT, {"reason": message[:200]})

    def _confirm(self, plan: Plan) -> bool:
        if plan.needs_delete_confirmation and not self.cb.confirm:
            return False                                          # suppression massive : jamais sans confirmation explicite
        return self.cb.confirm(plan) if self.cb.confirm else True

    def _check_disk(self, plan: Plan) -> None:
        need = plan.bytes_to_receive
        free = shutil.disk_usage(self.root).free
        if need and free < need * 1.1 + 64 * 1024 * 1024:
            raise SyncError(f"Espace disque insuffisant : {need / 1_048_576:.0f} Mo à recevoir, {free / 1_048_576:.0f} Mo libres.")

    # ── écriture sûre ────────────────────────────────────────────────────────
    def _target(self, rel: str) -> Path:
        """Chemin local sûr : aucun composant ne doit être un lien symbolique ; crée les dossiers manquants."""
        current = self.root
        for part in rel.split("/")[:-1]:
            current = current / part
            if current.is_symlink():
                raise SyncError(f"Dossier lié refusé : {rel}")
            if current.exists() and not current.is_dir():
                raise SyncError(f"Un fichier occupe l'emplacement d'un dossier : {rel}")
            current.mkdir(exist_ok=True)
        target = self.root / rel
        if target.is_symlink() or target.is_dir():
            raise SyncError(f"Emplacement non remplaçable : {rel}")
        return target

    def _unchanged_locally(self, rel: str) -> bool:
        """Le fichier n'a pas bougé sur MON disque depuis l'analyse (sinon on ne l'écrase pas)."""
        known = self._expected.get(rel)
        path = self.root / rel
        try:
            st = path.lstat()
        except OSError:
            return known is None
        if known is None:
            return False                                           # apparu depuis l'analyse
        return st.st_size == known.size and st.st_mtime_ns == known.mtime_ns

    def _apply_deletes(self, plan: Plan) -> None:
        for rel in plan.deletes:
            self._check()
            if not self._unchanged_locally(rel):
                self.result.skipped.append(f"{rel} (modifié pendant la synchronisation)")
                continue
            self.backup.preserve(rel)
            with contextlib.suppress(OSError):
                (self.root / rel).unlink()
                self.result.deleted += 1
            self._progress()

    def _progress(self, force: bool = False) -> None:
        self._done += 1
        now = time.monotonic()
        if force or now - self._last_flush > 1.0 or self._done % 20 == 0:
            self.state.write_journal(done=self._done)
            self._last_flush = now
        self._emit("progress", done=self._done)

    # ── réception ────────────────────────────────────────────────────────────
    def _pull(self, plan: Plan, remote: Manifest) -> None:
        self._emit("receive", files=len(plan.pulls), bytes=plan.bytes_to_receive)
        _send_json(self.link, M_PULL_BEGIN, {})
        pulls = plan.pulls
        for i in range(0, len(pulls), WANT_BATCH):
            batch = pulls[i:i + WANT_BATCH]
            _send_json(self.link, M_WANT, {"files": [[p.rel, p.entry.sha] for p in batch]})
            for pull in batch:
                self._receive_one(pull)
        _send_json(self.link, M_PULL_END, {})

    def _receive_one(self, pull: Pull) -> None:
        self._check()
        _, payload = self._recv(M_FILE)
        header = _json(payload)
        if header.get("rel") != pull.rel:
            raise SyncError("Le pair n'a pas respecté l'ordre demandé.")
        if not header.get("ok"):
            self.result.skipped.append(f"{pull.rel} ({header.get('reason', 'refusé par le pair')})")
            self._progress()
            return
        size = header.get("size")
        if type(size) is not int or size != pull.entry.size:
            raise SyncError(f"Taille annoncée incohérente pour {pull.rel}.")
        dest_rel = pull.dest
        if self.ignore.skips_path(dest_rel) and pull.mode != "conflict_copy":
            raise SyncError(f"Chemin exclu reçu : {pull.rel}")
        target = self._target(dest_rel)
        tmp = target.with_name(f".{target.name}.{os.getpid()}{PART_SUFFIX}")
        digest, received = hashlib.sha256(), 0
        try:
            with open(tmp, "wb") as handle:
                while True:
                    kind, chunk = self._recv(M_DATA, M_END)
                    if kind == M_END:
                        break
                    received += len(chunk)
                    if received > size:
                        raise SyncError(f"Fichier plus gros qu'annoncé : {pull.rel}")
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if received != size or digest.hexdigest() != pull.entry.sha:
                self.result.skipped.append(f"{pull.rel} (modifié chez le pair pendant la synchronisation)")
                tmp.unlink(missing_ok=True)
                self._progress()
                return
            if pull.mode in ("update", "merge") and not self._unchanged_locally(pull.dest if pull.mode == "update" else pull.rel):
                self.result.skipped.append(f"{pull.dest} (modifié chez vous pendant la synchronisation)")
                tmp.unlink(missing_ok=True)
                self._progress()
                return
            if pull.mode == "merge":
                if self._merge(pull, tmp):
                    return
                # fusion impossible (binaire, ou modifications qui se chevauchent) : on garde les DEUX versions
                target, dest_rel = self._target(pull.fallback), pull.fallback
                tmp2 = target.with_name(f".{target.name}.{os.getpid()}{PART_SUFFIX}")
                os.replace(tmp, tmp2)
                tmp = tmp2
                self._install(tmp, target, dest_rel, pull.entry)
                return
            self._install(tmp, target, pull.dest, pull.entry)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _install(self, tmp: Path, target: Path, rel: str, entry: Entry) -> None:
        self.backup.preserve(rel)
        if entry.exe and os.name == "posix":
            tmp.chmod(0o755)
        elif os.name == "posix":
            tmp.chmod(0o644)
        with contextlib.suppress(OSError):
            os.utime(tmp, ns=(entry.mtime_ns, entry.mtime_ns))
        os.replace(tmp, target)
        self.result.received += 1
        self._progress()

    def _merge(self, pull: Pull, tmp: Path) -> bool:
        """Fusion à trois voies du texte local et du texte reçu ; False si impossible ou en conflit."""
        try:
            local_bytes = (self.root / pull.rel).read_bytes()
            remote_bytes = tmp.read_bytes()
        except OSError:
            return False
        if not (is_text(local_bytes) and is_text(remote_bytes)):
            return False
        base_sha = self.state.base().get(pull.rel)
        base_text = self.state.blob(base_sha) or ""
        merged, conflict = diff3(base_text, local_bytes.decode("utf-8"), remote_bytes.decode("utf-8"))
        if conflict:
            return False
        target = self._target(pull.rel)
        out = tmp.with_name(f".{target.name}.merge{PART_SUFFIX}")
        out.write_bytes(merged.encode("utf-8"))
        tmp.unlink(missing_ok=True)
        entry = Entry(hashlib.sha256(merged.encode("utf-8")).hexdigest(), len(merged.encode("utf-8")),
                      time.time_ns(), pull.entry.exe)
        self._install(out, target, pull.rel, entry)
        return True

    # ── service ──────────────────────────────────────────────────────────────
    def _serve(self, local: Manifest) -> None:
        kind, _ = self._recv(M_PULL_BEGIN)
        while True:
            kind, payload = self._recv(M_WANT, M_PULL_END)
            if kind == M_PULL_END:
                return
            wanted = _json(payload).get("files", [])
            if not isinstance(wanted, list) or len(wanted) > WANT_BATCH:
                raise SyncError("demande invalide du pair")
            for item in wanted:
                self._send_file(item, local)

    def _send_file(self, item, local: Manifest) -> None:
        self._check()
        try:
            rel, sha = item
        except (TypeError, ValueError):
            raise SyncError("demande invalide du pair") from None
        cleaned = valid_rel(rel)
        entry = local.get(cleaned) if cleaned else None
        if entry is None or entry.sha != sha:
            _send_json(self.link, M_FILE, {"rel": rel, "ok": False, "reason": "fichier inconnu ou modifié"})
            return
        path = self.root / cleaned
        # Le fichier a pu être remplacé pendant MA réception (fusion, version du pair…) : l'original est alors dans la
        # sauvegarde (lien ou copie), et c'est lui que le pair attend (son manifeste date d'avant).
        try:
            st = path.lstat()
            current = st.st_size == entry.size and st.st_mtime_ns == entry.mtime_ns
        except OSError:
            current = False
        source = path if current else self.backup.files / cleaned
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(source, flags)
        except OSError:
            _send_json(self.link, M_FILE, {"rel": rel, "ok": False, "reason": "illisible"})
            return
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if st.st_mode & 0o170000 != 0o100000 or st.st_size != entry.size:
                _send_json(self.link, M_FILE, {"rel": rel, "ok": False, "reason": "modifié"})
                return
            _send_json(self.link, M_FILE, {"rel": rel, "ok": True, "size": entry.size})
            while chunk := handle.read(CHUNK):
                self.link.send(M_DATA, chunk)
        self.link.send(M_END, b"")

    # ── fin ──────────────────────────────────────────────────────────────────
    def _finish(self, plan: Plan) -> None:
        self._emit("verify")
        final, _ = scan(self.root, self.ignore, self.state.cache_file, self.options.max_file_bytes, self.cancel)
        self._send_manifest(final, M_FINAL)
        theirs = self._recv_manifest(M_FINAL)
        agreed = {rel: e.sha for rel, e in final.items() if rel in theirs and theirs[rel].sha == e.sha}
        self.result.differences = sorted((set(final) | set(theirs)) - set(agreed))
        self.state.save_base(agreed)
        self.state.keep_blobs(self.root, agreed)
        self.state.write_journal(status="done", finished=time.time(), done=self._done)
        self.result.status = "differences" if self.result.differences else "synced"
        self.result.message = ("Synchronisation terminée." if not self.result.differences
                               else f"Terminée ; {len(self.result.differences)} fichier(s) restent différents (choix de stratégie ou conflits).")



def sync_share(root: Path, state_dir: Path, link: Link, initiator: bool, options: Options, peer: str,
               callbacks: Callbacks | None = None, cancel: threading.Event | None = None) -> Result:
    """Point d'entrée : exécute une synchronisation complète côté `initiator` ou répondant."""
    engine = ShareSync(root, State(state_dir), link, initiator, options, peer, callbacks, cancel)
    return engine.run()
