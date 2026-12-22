"""Moteur de synchronisation d'un projet : plan, stratégies de conflit, sauvegarde, reprise, retour arrière, sécurité."""

from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path

import pytest
from p2p import projectsync as ps
from p2p.channel import ChannelClosed

OLD = time.time_ns() - 60 * 10**9          # des dates « de confiance » (anciennes) pour le cache d'empreintes


# ── lien en mémoire entre deux moteurs ───────────────────────────────────────────────────────────────────────────

class MemLink:
    def __init__(self, inbox, outbox, hook=None):
        self.inbox, self.outbox, self.hook, self.sent = inbox, outbox, hook, 0

    def send(self, kind, payload=b""):
        self.sent += 1
        if self.hook:
            self.hook(self, kind)
        self.outbox.put((kind, payload))

    def recv(self, timeout=None):
        try:
            item = self.inbox.get(timeout=timeout or 30)
        except queue.Empty as exc:
            raise ChannelClosed("délai dépassé") from exc
        if item is None:
            raise ChannelClosed("fermé")
        return item


def link_pair(hook_a=None, hook_b=None):
    ab, ba = queue.Queue(), queue.Queue()
    return MemLink(ba, ab, hook_a), MemLink(ab, ba, hook_b)


def write(root: Path, rel: str, text: str | bytes, age: int = 60) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    stamp = time.time_ns() - age * 10**9
    os.utime(path, ns=(stamp, stamp))
    return path


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git/" not in p.as_posix() and not p.name.endswith(ps.PART_SUFFIX)}


class Pair:
    """Deux copies d'un projet (Alice = initiatrice, Bob = répondant) et leurs dossiers d'état."""

    def __init__(self, tmp_path: Path):
        self.a, self.b = tmp_path / "alice", tmp_path / "bob"
        self.sa, self.sb = tmp_path / "state-a", tmp_path / "state-b"
        for folder in (self.a, self.b):
            folder.mkdir()

    def run(self, strat_a="ask", strat_b="ask", cb_a=None, cb_b=None, hook_a=None, hook_b=None, cancel_a=None,
            opts_a=None, opts_b=None):
        la, lb = link_pair(hook_a, hook_b)
        out = {}

        def side(name, root, state, link, initiator, strategy, cb, cancel, opts):
            out[name] = ps.sync_share(root, state, link, initiator, opts or ps.Options(strategy=strategy),
                                      "Bob" if initiator else "Alice", cb, cancel)

        ta = threading.Thread(target=side, args=("a", self.a, self.sa, la, True, strat_a, cb_a, cancel_a, opts_a))
        tb = threading.Thread(target=side, args=("b", self.b, self.sb, lb, False, strat_b, cb_b, None, opts_b))
        ta.start()
        tb.start()
        ta.join(60)
        tb.join(60)
        assert not ta.is_alive() and not tb.is_alive(), "synchronisation bloquée"
        return out["a"], out["b"]


@pytest.fixture
def pair(tmp_path):
    return Pair(tmp_path)


# ── cas simples ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_first_sync_copies_everything_both_ways(pair):
    write(pair.a, "src/main.py", "print('a')\n")
    write(pair.a, "README.md", "# projet\n")
    write(pair.b, "notes/todo.txt", "à faire\n")
    ra, rb = pair.run()
    assert ra.status == rb.status == "synced", (ra.message, rb.message)
    assert tree(pair.a) == tree(pair.b) and len(tree(pair.a)) == 3
    assert ra.received == 1 and rb.received == 2


def test_second_sync_is_a_noop_and_incremental_changes_flow(pair):
    write(pair.a, "a.txt", "un\n")
    pair.run()
    ra, rb = pair.run()
    assert ra.status == "synced" and ra.received == rb.received == 0
    write(pair.a, "a.txt", "un\ndeux\n", age=1)
    write(pair.b, "b.txt", "b\n", age=1)
    pair.run()
    assert tree(pair.a) == tree(pair.b) and tree(pair.b)["a.txt"] == b"un\ndeux\n"


def test_deletion_propagates_with_backup(pair):
    write(pair.a, "x.txt", "x\n")
    write(pair.a, "y.txt", "y\n")
    pair.run()
    (pair.a / "x.txt").unlink()
    pair.run()
    assert not (pair.b / "x.txt").exists() and (pair.b / "y.txt").exists()
    saved = pair.sb / "backup" / "files" / "x.txt"
    assert saved.read_text() == "x\n"                              # récupérable dans la sauvegarde


def test_executable_bit_and_mtime_are_kept(pair):
    path = write(pair.a, "run.sh", "#!/bin/sh\n")
    path.chmod(0o755)
    pair.run()
    got = pair.b / "run.sh"
    assert os.access(got, os.X_OK) and abs(got.stat().st_mtime_ns - path.stat().st_mtime_ns) < 10**6


def test_default_ignores_and_symlinks_are_not_synced(pair):
    write(pair.a, "ok.txt", "ok")
    write(pair.a, "node_modules/x/lib.js", "x")
    write(pair.a, ".git/config", "[core]")
    write(pair.a, "a.conflit-bob-20260101-000000.txt", "x")
    (pair.a / "lien").symlink_to(pair.a / "ok.txt")
    write(pair.a, ".voktoraignore", "*.log\nsecret/\n")
    write(pair.a, "debug.log", "x")
    write(pair.a, "secret/key", "x")
    pair.run()
    assert set(tree(pair.b)) == {"ok.txt", ".voktoraignore"}


# ── conflits : une stratégie à la fois ───────────────────────────────────────────────────────────────────────────

def diverged(pair, base="un\ndeux\ntrois\n", a_text="UN\ndeux\ntrois\n", b_text="un\ndeux\nTROIS\n"):
    write(pair.a, "f.txt", base)
    pair.run()
    write(pair.a, "f.txt", a_text, age=5)
    write(pair.b, "f.txt", b_text, age=2)


def test_strategy_mine_keeps_each_side_own_version(pair):
    diverged(pair)
    ra, rb = pair.run("mine", "mine")
    assert (pair.a / "f.txt").read_text() == "UN\ndeux\ntrois\n" and (pair.b / "f.txt").read_text() == "un\ndeux\nTROIS\n"
    assert ra.status == "differences" and ra.differences == ["f.txt"] and ra.conflicts[0].resolution == "mine"


def test_strategy_theirs_takes_the_other_version(pair):
    diverged(pair)
    pair.run("theirs", "mine")                                      # Alice prend celle de Bob ; Bob garde la sienne
    assert (pair.a / "f.txt").read_text() == "un\ndeux\nTROIS\n" == (pair.b / "f.txt").read_text()


def test_strategy_newest_is_symmetric(pair):
    diverged(pair)
    pair.run("newest", "newest")
    assert (pair.a / "f.txt").read_text() == (pair.b / "f.txt").read_text() == "un\ndeux\nTROIS\n"   # Bob plus récent


def test_strategy_merge_combines_non_overlapping_edits(pair):
    diverged(pair)
    ra, rb = pair.run("merge", "merge")
    assert ra.status == rb.status == "synced"
    assert (pair.a / "f.txt").read_text() == (pair.b / "f.txt").read_text() == "UN\ndeux\nTROIS\n"


def test_merge_falls_back_to_keeping_both_on_overlap_and_binary(pair):
    diverged(pair, a_text="un\nA\ntrois\n", b_text="un\nB\ntrois\n")
    write(pair.a, "img.bin", b"\0\1\2")
    ra, _ = pair.run("merge", "merge")
    copies = [p for p in tree(pair.a) if ".conflit-" in p]
    assert len(copies) >= 1 and (pair.a / "f.txt").read_text() == "un\nA\ntrois\n"
    assert any(c.resolution == "keep_both" for c in ra.conflicts) or any("conflit" in p for p in copies)


def test_strategy_keep_both_adds_a_conflict_copy_that_does_not_travel_back(pair):
    diverged(pair)
    pair.run("keep_both", "keep_both")
    copies_a = [p for p in tree(pair.a) if ".conflit-" in p]
    copies_b = [p for p in tree(pair.b) if ".conflit-" in p]
    assert len(copies_a) == len(copies_b) == 1 and copies_a[0].startswith("f.conflit-Bob-") and copies_a[0].endswith(".txt")
    assert (pair.a / "f.txt").read_text() == "UN\ndeux\ntrois\n"                 # la mienne est intacte
    assert (pair.a / copies_a[0]).read_text() == "un\ndeux\nTROIS\n"
    again_a, _ = pair.run("keep_both", "keep_both")
    assert len([p for p in tree(pair.a) if ".conflit-" in p]) == 1               # les copies ne sont pas re-synchronisées


def test_strategy_skip_touches_nothing(pair):
    diverged(pair)
    ra, _ = pair.run("skip", "skip")
    assert (pair.a / "f.txt").read_text() == "UN\ndeux\ntrois\n" and ra.status == "differences"


def test_strategy_ask_uses_the_callback_per_conflict(pair):
    diverged(pair)
    seen = []

    def decide(conflict):
        seen.append((conflict.rel, conflict.kind))
        return "theirs"

    pair.run("ask", "mine", cb_a=ps.Callbacks(decide=decide))
    assert seen == [("f.txt", "both_modified")] and (pair.a / "f.txt").read_text() == "un\ndeux\nTROIS\n"


def test_ask_without_callback_is_safe(pair):
    diverged(pair)
    pair.run("ask", "ask")
    assert (pair.a / "f.txt").read_text() == "UN\ndeux\ntrois\n" and (pair.b / "f.txt").read_text() == "un\ndeux\nTROIS\n"


def test_modified_vs_deleted(pair):
    write(pair.a, "f.txt", "base\n")
    write(pair.a, "g.txt", "keep\n")
    pair.run()
    (pair.a / "f.txt").unlink()
    write(pair.b, "f.txt", "modifié par Bob\n", age=2)
    pair.run("keep_both", "keep_both")                              # le survivant est restauré
    assert (pair.a / "f.txt").read_text() == "modifié par Bob\n"
    # 2e cas, stratégie « theirs » : Alice a modifié, Bob a supprimé → Bob impose sa suppression à Alice
    (pair.b / "g.txt").unlink()
    write(pair.a, "g.txt", "modifié par Alice\n", age=2)
    pair.run("theirs", "theirs")
    assert not (pair.a / "g.txt").exists()


def test_both_added_same_name_conflicts(pair):
    write(pair.a, "new.txt", "version A\n")
    write(pair.b, "new.txt", "version B\n")
    pair.run("theirs", "mine")
    assert (pair.a / "new.txt").read_text() == "version B\n"


# ── sauvegarde, journal, retour arrière ─────────────────────────────────────────────────────────────────────────

def test_backup_holds_the_pre_sync_state_and_rollback_restores_it(pair):
    write(pair.a, "keep.txt", "inchangé\n")
    write(pair.a, "edit.txt", "v1\n")
    write(pair.a, "gone.txt", "bye\n")
    pair.run()
    before = tree(pair.b)
    write(pair.a, "edit.txt", "v2\n", age=3)
    write(pair.a, "added.txt", "nouveau\n", age=3)
    (pair.a / "gone.txt").unlink()
    pair.run()
    assert tree(pair.b)["edit.txt"] == b"v2\n" and "added.txt" in tree(pair.b) and "gone.txt" not in tree(pair.b)
    restored, removed = ps.rollback(ps.State(pair.sb), pair.b)
    assert tree(pair.b) == before and (restored, removed) == (2, 1)
    assert ps.State(pair.sb).journal()["status"] == "rolled_back"


def test_each_new_sync_replaces_the_previous_backup(pair):
    write(pair.a, "f.txt", "1\n")
    pair.run()
    write(pair.a, "f.txt", "2\n", age=3)
    pair.run()
    write(pair.a, "f.txt", "3\n", age=2)
    pair.run()
    backup = ps.Backup(ps.State(pair.sb), pair.b)
    assert backup.count() == 1 and (pair.sb / "backup" / "files" / "f.txt").read_text() == "2\n"


def test_rollback_without_backup_is_refused(pair):
    with pytest.raises(ps.SyncError):
        ps.rollback(ps.State(pair.sb), pair.b)


def test_interrupted_sync_is_marked_incomplete_then_resumed_keeping_the_original_backup(pair):
    for i in range(30):
        write(pair.a, f"f{i:02}.txt", f"contenu {i}\n" * 100)
    pair.run()
    for i in range(30):
        write(pair.a, f"f{i:02}.txt", f"CHANGÉ {i}\n" * 100, age=3)
    original = {f"f{i:02}.txt": f"contenu {i}\n" * 100 for i in range(30)}
    state_b = ps.State(pair.sb)

    # coupure : Alice s'arrête après quelques fichiers (la connexion « tombe » au 12e cadre envoyé par Alice)
    def drop(link, kind):
        if kind == ps.M_DATA and link.sent > 40:
            raise ChannelClosed("coupure réseau simulée")
    ra, rb = pair.run(hook_a=drop)
    assert rb.status == "incomplete" and "pas terminée" in rb.message
    assert state_b.incomplete() and state_b.journal()["status"] == "interrupted"
    mixed = tree(pair.b)
    assert any(v.startswith("CHANGÉ".encode()) for v in mixed.values()) and any(v.startswith(b"contenu") for v in mixed.values())
    assert all(not name.endswith(ps.PART_SUFFIX) for name in os.listdir(pair.b))      # aucun fichier temporaire oublié

    seen = {}
    ra, rb = pair.run(cb_b=ps.Callbacks(event=lambda stage, info: seen.setdefault(stage, info)))
    assert seen["plan"]["resumed"] is True and rb.status == "synced"
    assert tree(pair.a) == tree(pair.b) and not state_b.incomplete()
    # la sauvegarde d'origine a été conservée pendant la reprise : le retour arrière retrouve l'état d'avant TOUT
    ps.rollback(state_b, pair.b)
    assert {k: v.decode() for k, v in tree(pair.b).items()} == original


def test_user_edit_during_sync_is_not_overwritten(pair):
    write(pair.a, "f.txt", "base\n")
    pair.run()
    write(pair.a, "f.txt", "venant d'Alice\n", age=3)

    def edit_locally(stage, info):
        if stage == "receive":                                       # Bob modifie son fichier après l'analyse
            write(pair.b, "f.txt", "édité à la main chez Bob\n", age=0)

    ra, rb = pair.run(cb_b=ps.Callbacks(event=edit_locally))
    assert (pair.b / "f.txt").read_text() == "édité à la main chez Bob\n"
    assert any("modifié chez vous pendant" in s for s in rb.skipped)


def test_declined_confirmation_changes_nothing(pair):
    write(pair.a, "a.txt", "a")
    write(pair.b, "b.txt", "b")
    ra, rb = pair.run(cb_b=ps.Callbacks(confirm=lambda plan: False))
    assert ra.status == rb.status == "declined" and tree(pair.a) == {"a.txt": b"a"} and tree(pair.b) == {"b.txt": b"b"}
    assert not (pair.sb / "backup").exists()


def test_confirm_receives_the_plan_before_any_change(pair):
    write(pair.a, "a.txt", "a")
    plans = []

    def confirm(plan):
        plans.append((plan.summary(), (pair.b / "a.txt").exists()))
        return True

    pair.run(cb_b=ps.Callbacks(confirm=confirm))
    assert plans[0][1] is False and "1 fichier(s) à recevoir" in plans[0][0]


def test_mass_deletion_needs_explicit_confirmation(pair):
    for i in range(40):
        write(pair.a, f"f{i}.txt", f"{i}")
    pair.run()
    for i in range(40):
        (pair.a / f"f{i}.txt").unlink()
    write(pair.a, "garde.txt", "x")
    ra, rb = pair.run()                                              # sans rappel de confirmation : refusé
    assert rb.status == "declined" and len(tree(pair.b)) == 40
    ra, rb = pair.run(cb_b=ps.Callbacks(confirm=lambda plan: plan.needs_delete_confirmation))
    assert rb.status == "synced" and set(tree(pair.b)) == {"garde.txt"}


def test_cancel_stops_cleanly_without_partial_files(pair):
    for i in range(20):
        write(pair.a, f"f{i}.txt", "x" * 200_000)
    cancel = threading.Event()
    ra, rb = pair.run(cancel_a=cancel, hook_a=lambda link, kind: cancel.set() if kind == ps.M_DATA and link.sent > 15 else None)
    assert ra.status in ("cancelled", "incomplete") and rb.status in ("incomplete", "cancelled")
    assert not [n for n in os.listdir(pair.b) if n.endswith(ps.PART_SUFFIX)]


# ── sécurité face à un pair malveillant ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rel", ["../evil.txt", "/etc/passwd", "a/../../x", ".git/hooks/pre-commit", ".GIT/config", "a\\b",
                                  "c:/x", "a\0b", "x" * 300, "dir/ending.", ""])
def test_malicious_paths_are_rejected(rel):
    assert ps.valid_rel(rel) is None


@pytest.mark.parametrize("rel", ["a.txt", "dir/sub/file.rs", "été/café.txt", ".voktoraignore", "dir/.hidden"])
def test_normal_paths_are_accepted(rel):
    assert ps.valid_rel(rel) == rel


class EvilPeer:
    """Pair qui répond avec un manifeste piégé : l'autre côté ne doit rien écrire hors du projet."""

    def __init__(self, files):
        self.files, self.out, self.sent = files, queue.Queue(), []

    def send(self, kind, payload=b""):
        self.sent.append((kind, payload))

    def recv(self, timeout=None):
        if not self.out.empty():
            return self.out.get()
        raise ChannelClosed("fin")


def test_manifest_with_traversal_paths_creates_nothing_outside(tmp_path):
    import json
    root = tmp_path / "proj"
    root.mkdir()
    link = EvilPeer([])
    sha = "a" * 64
    entries = [["../escape.txt", sha, 5, 1, False], [".git/hooks/post-commit", sha, 5, 1, True],
               ["ok.txt", sha, 5, 1, False], ["/abs", sha, 1, 1, False], ["x", "pas-un-sha", 1, 1, False],
               ["neg.txt", sha, -4, 1, False]]
    link.out.put((ps.M_MANIFEST, json.dumps({"part": entries, "last": True}).encode()))
    link.out.put((ps.M_READY, b'{"go": true}'))
    result = ps.sync_share(root, tmp_path / "st", link, True, ps.Options(), "Eve")
    wanted = [json.loads(p)["files"] for k, p in link.sent if k == ps.M_WANT]
    assert wanted == [[["ok.txt", sha]]]                              # seule l'entrée saine est demandée
    assert not (tmp_path / "escape.txt").exists() and not (root / ".git").exists()
    assert result.status in ("incomplete", "error", "cancelled")


def test_oversized_or_wrong_data_from_peer_is_never_installed(tmp_path):
    import hashlib
    import json
    root = tmp_path / "proj"
    root.mkdir()
    good = b"contenu"
    sha = hashlib.sha256(good).hexdigest()
    link = EvilPeer([])
    link.out.put((ps.M_MANIFEST, json.dumps({"part": [["f.txt", sha, len(good), 1, False]], "last": True}).encode()))
    link.out.put((ps.M_READY, b'{"go": true}'))
    link.out.put((ps.M_PULL_BEGIN, b"{}"))
    link.out.put((ps.M_PULL_END, b"{}"))
    link.out.put((ps.M_FILE, json.dumps({"rel": "f.txt", "ok": True, "size": len(good)}).encode()))
    link.out.put((ps.M_DATA, b"CONTENU-DIFFERENT"[:len(good)]))                 # même taille, mauvais contenu
    link.out.put((ps.M_END, b""))
    ps.sync_share(root, tmp_path / "st", link, True, ps.Options(), "Eve")
    assert not (root / "f.txt").exists()
    assert not [n for n in os.listdir(root) if n.endswith(ps.PART_SUFFIX)]


def test_server_side_refuses_requests_for_unlisted_or_changed_files(pair):
    write(pair.a, "secret-hors-manifeste.txt", "x")
    state = ps.State(pair.sa)
    engine = ps.ShareSync(pair.a, state, link_pair()[0], True, ps.Options(), "Eve")
    sent = []
    engine.link = type("L", (), {"send": lambda self, k, p=b"": sent.append((k, p))})()
    engine._send_file(["../../etc/passwd", "0" * 64], {})
    engine._send_file(["secret-hors-manifeste.txt", "0" * 64], {})
    assert all(b'"ok":false' in p for _k, p in sent) and len(sent) == 2


def test_symlinked_directory_in_target_is_refused(tmp_path):
    root = tmp_path / "proj"
    outside = tmp_path / "dehors"
    root.mkdir()
    outside.mkdir()
    (root / "d").symlink_to(outside)
    engine = ps.ShareSync(root, ps.State(tmp_path / "st"), link_pair()[0], True, ps.Options(), "Eve")
    with pytest.raises(ps.SyncError):
        engine._target("d/f.txt")
    assert list(outside.iterdir()) == []


def test_disk_space_is_checked(pair, monkeypatch):
    write(pair.a, "big.txt", "x" * 1000)
    monkeypatch.setattr(ps.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    ra, rb = pair.run()
    assert rb.status in ("error", "incomplete") and "Espace disque insuffisant" in rb.message
    assert not (pair.b / "big.txt").exists()


def test_files_larger_than_the_limit_are_skipped_and_reported(pair):
    write(pair.a, "gros.bin", b"x" * 5000)
    write(pair.a, "petit.txt", "ok")
    ra, rb = pair.run(opts_a=ps.Options(max_file_bytes=1000), opts_b=ps.Options(max_file_bytes=1000))
    assert set(tree(pair.b)) == {"petit.txt"} and any("gros.bin" in s for s in ra.skipped)


def test_conflict_name_formats():
    assert ps.conflict_name("a/b/f.txt", "Bob Dupont", "S") == "a/b/f.conflit-BobDupont-S.txt"
    assert ps.conflict_name("Makefile", "x", "S") == "Makefile.conflit-x-S"
    assert ps.conflict_name(".env", "x", "S") == ".env.conflit-x-S"
    assert ps.conflict_name("f.tar.gz", "../../x", "S") == "f.tar.conflit-x-S.gz"
