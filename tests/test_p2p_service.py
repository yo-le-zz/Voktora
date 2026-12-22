"""Deux services P2P réels (TCP local) : contacts, discussion, partage, synchronisation, refus, coupures."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from p2p.identity import Identity
from p2p.service import Hooks, P2PService, address_allowed
from p2p.session import SessionError
from p2p.store import P2PStore


class Peer:
    def __init__(self, tmp_path: Path, name: str):
        self.name = name
        self.store = P2PStore(tmp_path / f"data-{name}")
        self.identity = Identity.generate(name)
        self.chats: list[tuple[str, str]] = []
        self.offers: list = []
        self.accept_dir: Path | None = None
        self.allow_sync = True
        self.decisions: dict[str, str] = {}
        self.plans: list = []
        self.done: list = []
        self.events: list[str] = []
        self.hooks = Hooks(
            chat=lambda c, e: self.chats.append((c.label, e["text"])),
            offer=self._offer, sync_request=lambda share, c: self.allow_sync,
            conflict=lambda share, conflict: self.decisions.get(conflict.rel, "skip"),
            confirm=lambda share, plan: (self.plans.append(plan), True)[1],
            sync_event=lambda share, stage, info: self.events.append(stage),
            sync_done=lambda share, result: self.done.append(result))
        self.service = P2PService(self.store, self.identity, self.hooks, port=0)
        self.service.fast_ping = True
        assert self.service.start()
        self.root = tmp_path / f"projet-{name}"
        self.root.mkdir()

    def _offer(self, contact, share_id, name):
        self.offers.append((contact.label, name))
        return str(self.accept_dir) if self.accept_dir else None

    def add(self, other: Peer, label: str):
        return self.store.add_contact(other.identity.string, label, f"127.0.0.1:{other.service.port}")

    def stop(self):
        self.service.stop()


@pytest.fixture
def duo(tmp_path):
    alice, bob = Peer(tmp_path, "alice"), Peer(tmp_path, "bob")
    ca = alice.add(bob, "Bob")
    cb = bob.add(alice, "Alice")
    yield alice, bob, ca, cb
    alice.stop()
    bob.stop()


def wait(condition, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def write(root: Path, rel: str, text: str, age: int = 60):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    stamp = time.time_ns() - age * 10**9
    os.utime(path, ns=(stamp, stamp))


def shared(duo, **kw):
    alice, bob, ca, cb = duo
    session = alice.service.connect(ca)
    bob.accept_dir = bob.root
    share = alice.service.share_project(ca.pub, str(alice.root), "Projet", **kw)
    return session, share


# ── connexion et discussion ──────────────────────────────────────────────────────────────────────────────────────

def test_connect_and_chat_both_ways(duo):
    alice, bob, ca, cb = duo
    session = alice.service.connect(ca)
    assert wait(lambda: bob.service.session(cb.pub) is not None)
    assert alice.service.online() == [ca.pub]
    session.send_chat("salut Bob")
    assert wait(lambda: bob.chats == [("Alice", "salut Bob")])
    bob.service.session(cb.pub).send_chat("salut Alice")
    assert wait(lambda: alice.chats == [("Bob", "salut Alice")])
    assert [m["text"] for m in alice.store.chat(ca.pub)] == ["salut Bob", "salut Alice"]
    assert alice.store.contact(ca.pub).remote_name == "bob" and bob.store.contact(cb.pub).remote_name == "alice"


def test_chat_requires_both_online(duo):
    alice, bob, ca, cb = duo
    session = alice.service.connect(ca)
    assert wait(lambda: bob.service.session(cb.pub) is not None)
    bob.stop()
    assert wait(lambda: not session.open)
    with pytest.raises(SessionError, match="hors ligne"):
        session.send_chat("tu es là ?")
    with pytest.raises(SessionError):
        alice.service.connect(ca)                                    # Bob ne répond plus
    assert alice.store.chat(ca.pub) == []                            # rien n'est mis en attente ni enregistré


def test_stranger_is_refused_and_cannot_chat(duo, tmp_path):
    alice, bob, ca, cb = duo
    mallory = Peer(tmp_path, "mallory")
    contact = mallory.store.add_contact(bob.identity.string, "Bob", f"127.0.0.1:{bob.service.port}")
    with pytest.raises(SessionError):
        mallory.service.connect(contact)
    assert bob.service.online() == [] and bob.chats == []
    mallory.stop()


def test_wrong_key_for_the_contact_is_detected(duo, tmp_path):
    alice, bob, ca, cb = duo
    eve = Peer(tmp_path, "eve")                                      # Eve écoute au port que « Bob » devrait avoir
    alice.store.update_contact(ca.pub, address=f"127.0.0.1:{eve.service.port}")
    eve.store.add_contact(alice.identity.string, "Alice")
    with pytest.raises(SessionError, match="pas la personne attendue"):
        alice.service.connect(alice.store.contact(ca.pub))
    eve.stop()


def test_public_addresses_are_refused_by_default(duo):
    alice, _bob, ca, _cb = duo
    assert address_allowed("127.0.0.1", False) and address_allowed("192.168.1.5", False)
    assert address_allowed("100.101.102.103", False)
    assert not address_allowed("8.8.8.8", False) and address_allowed("8.8.8.8", True)
    assert not address_allowed("hote-qui-nexiste-pas.invalid", False)
    alice.store.update_contact(ca.pub, address="8.8.8.8:47830")
    with pytest.raises(SessionError, match="Adresse refusée"):
        alice.service.connect(alice.store.contact(ca.pub))


def test_contact_without_address_cannot_be_dialed_but_can_dial_us(duo, tmp_path):
    alice, bob, ca, cb = duo
    alice.store.update_contact(ca.pub, address="")
    with pytest.raises(SessionError, match="Adresse"):
        alice.service.connect(alice.store.contact(ca.pub))
    bob.service.connect(cb)                                          # l'inverse fonctionne
    assert wait(lambda: alice.service.session(ca.pub) is not None)


# ── partage et synchronisation ───────────────────────────────────────────────────────────────────────────────────

def test_share_offer_accept_and_manual_sync(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "src/main.py", "print('alice')\n")
    session, share = shared(duo)
    assert bob.offers == [("Alice", "Projet")] and bob.store.share(share.id).path == str(bob.root)
    result = session.sync(share.id).result(timeout=30)
    assert result.status == "synced" and (bob.root / "src" / "main.py").read_text() == "print('alice')\n"
    assert wait(lambda: bob.done and alice.done)
    assert alice.store.share(share.id).status == "synced" and bob.store.share(share.id).status == "synced"
    assert alice.store.share(share.id).last_sync > 0


def test_share_refused(duo):
    alice, bob, ca, cb = duo
    alice.service.connect(ca)
    bob.accept_dir = None
    with pytest.raises(SessionError, match="refusé"):
        alice.service.share_project(ca.pub, str(alice.root), "Projet")
    assert alice.store.shares() == [] and bob.store.shares() == []


def test_manual_mode_asks_the_other_user_and_can_decline(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "a.txt", "a")
    session, share = shared(duo)
    bob.allow_sync = False
    with pytest.raises(SessionError, match="refusée"):
        session.sync(share.id).result(timeout=30)
    assert not (bob.root / "a.txt").exists()


def test_auto_mode_syncs_without_asking_and_repeats(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "a.txt", "premier")
    bob.allow_sync = False                                           # le mode « auto » du répondant ne demande rien
    session, share = shared(duo, mode="auto")
    bob.store.update_share(share.id, mode="auto")
    assert wait(lambda: (bob.root / "a.txt").exists() and alice.done, 15)
    write(bob.root, "b.txt", "venu de Bob", age=1)
    assert wait(lambda: (alice.root / "b.txt").exists(), 15)


def test_conflict_strategies_are_personal_and_asked_through_the_hook(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "f.txt", "un\ndeux\ntrois\n")
    session, share = shared(duo, strategy="ask")
    bob.store.update_share(share.id, strategy="merge")
    session.sync(share.id).result(timeout=30)
    write(alice.root, "f.txt", "UN\ndeux\ntrois\n", age=5)
    write(bob.root, "f.txt", "un\ndeux\nTROIS\n", age=2)
    alice.decisions["f.txt"] = "keep_both"
    result = session.sync(share.id).result(timeout=30)
    assert (bob.root / "f.txt").read_text() == "UN\ndeux\nTROIS\n"                # Bob a fusionné
    assert (alice.root / "f.txt").read_text() == "UN\ndeux\ntrois\n"              # Alice garde la sienne…
    assert any(".conflit-" in n for n in os.listdir(alice.root))                  # …et la version de Bob à côté
    assert result.conflicts[0].resolution == "keep_both"


def test_crossed_sync_requests_resolve_without_deadlock(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "a.txt", "a")
    write(bob.root, "b.txt", "b")
    sa, share = shared(duo, mode="auto")
    bob.store.update_share(share.id, mode="auto")
    sb = bob.service.session(cb.pub)
    outcomes = []
    gate = threading.Barrier(2)

    def go(session):
        gate.wait()
        try:
            outcomes.append(session.sync(share.id).result(timeout=40).status)
        except SessionError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=go, args=(s,)) for s in (sa, sb)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert wait(lambda: (alice.root / "b.txt").exists() and (bob.root / "a.txt").exists(), 15), outcomes


def test_connection_loss_during_sync_leaves_a_flagged_incomplete_share_and_resumes(duo):
    alice, bob, ca, cb = duo
    for i in range(25):
        write(alice.root, f"f{i:02}.txt", f"v{i}\n" * 50_000)
    session, share = shared(duo)
    killed = threading.Event()
    real_event = bob.hooks.sync_event

    def cut(share_, stage, info):
        if stage == "progress" and info["done"] >= 4 and not killed.is_set():
            killed.set()
            bob.service.session(cb.pub).channel.close()                       # la connexion tombe en plein transfert
        real_event(share_, stage, info)

    bob.hooks.sync_event = cut
    try:
        session.sync(share.id).result(timeout=30)
    except Exception:                                                         # noqa: BLE001
        pass
    assert wait(lambda: "pas terminée" in bob.store.share(share.id).detail)       # le verdict final, pas l'état de départ
    assert bob.store.share(share.id).status == "incomplete"
    assert [s.id for s in bob.service.incomplete_shares()] == [share.id]
    bob.hooks.sync_event = real_event
    session2 = alice.service.connect(ca)
    result = session2.sync(share.id).result(timeout=40)
    assert result.status == "synced"
    assert wait(lambda: not bob.service.incomplete_shares())                      # le répondant termine de son côté
    assert sorted(os.listdir(alice.root)) == sorted(os.listdir(bob.root))


def test_rollback_restores_bobs_files_through_the_service(duo):
    alice, bob, ca, cb = duo
    write(alice.root, "f.txt", "v1\n")
    session, share = shared(duo)
    session.sync(share.id).result(timeout=30)
    assert wait(lambda: len(bob.done) == 1 and not bob.service.session(cb.pub).busy)     # le répondant a fini d'écrire
    write(alice.root, "f.txt", "v2\n", age=3)
    session.sync(share.id).result(timeout=30)
    assert wait(lambda: len(bob.done) == 2 and not bob.service.session(cb.pub).busy)
    assert (bob.root / "f.txt").read_text() == "v2\n"
    restored, removed = bob.service.rollback_share(share.id)
    assert (bob.root / "f.txt").read_text() == "v1\n" and restored == 1
    assert bob.store.share(share.id).status == "rolled_back"


def test_sync_of_unknown_share_is_refused(duo):
    alice, bob, ca, cb = duo
    session = alice.service.connect(ca)
    with pytest.raises(SessionError, match="pas partagé"):
        session.sync("deadbeef").result(timeout=10)


def test_chat_during_a_sync_is_delivered(duo):
    alice, bob, ca, cb = duo
    for i in range(10):
        write(alice.root, f"f{i}.txt", "x" * 300_000)
    session, share = shared(duo)
    future = session.sync(share.id)
    session.send_chat("ça arrive")
    future.result(timeout=40)
    assert wait(lambda: ("Alice", "ça arrive") in bob.chats)
    assert len([n for n in os.listdir(bob.root) if n.startswith("f")]) == 10


def test_service_port_in_use_is_reported(tmp_path):
    a = Peer(tmp_path, "a")
    other = P2PService(P2PStore(tmp_path / "x"), Identity.generate("x"), port=a.service.port)
    assert other.start() is False and "port" in other.last_error
    a.stop()
