"""Contacts, projets partagés, réglages et discussion : validation, droits privés, tolérance aux fichiers abîmés."""

from __future__ import annotations

import os

import pytest
from p2p.identity import Identity, IdentityError
from p2p.store import P2PStore, parse_address


@pytest.fixture
def store(tmp_path):
    return P2PStore(tmp_path)


@pytest.fixture
def bob():
    return Identity.generate("Bob")


def test_add_and_find_contact(store, bob):
    contact = store.add_contact(bob.string, "Bob", "192.168.1.20:47830")
    assert contact.pub == bob.public.hex() and contact.address == "192.168.1.20:47830" and not contact.verified
    assert store.contact(bob.public).label == "Bob" and store.contact(contact.pub).label == "Bob"
    assert [c.label for c in store.contacts()] == ["Bob"]
    store.update_contact(contact.pub, verified=True, remote_name="Robert")
    assert store.contact(bob.public).verified and store.contact(bob.public).remote_name == "Robert"


def test_contact_validation(store, bob):
    me = Identity.generate("Moi")
    with pytest.raises(IdentityError):
        store.add_contact(me.string, "Moi", own_public=me.public)
    with pytest.raises(IdentityError):
        store.add_contact("n'importe quoi", "X")
    with pytest.raises(ValueError):
        store.add_contact(bob.string, "   ")
    with pytest.raises(ValueError):
        store.add_contact(bob.string, "Bob", "pas-une-adresse")
    store.add_contact(bob.string, "Bob")
    with pytest.raises(ValueError, match="existe déjà"):
        store.add_contact(bob.string, "Bob 2")


@pytest.mark.parametrize("text,ok", [("127.0.0.1:47830", True), ("[::1]:80", True), ("hote.local:1", True), ("hote:0", False),
                                      ("hote:70000", False), ("hote", False), (":80", False), ("a b:80", False), ("", False),
                                      ("hote:abc", False)])
def test_parse_address(text, ok):
    if ok:
        assert parse_address(text)[1] > 0
    else:
        with pytest.raises(ValueError):
            parse_address(text)


def test_shares_lifecycle_and_removal_with_contact(store, bob, tmp_path):
    contact = store.add_contact(bob.string, "Bob")
    share = store.add_share(contact.pub, str(tmp_path / "projet"), "Mon projet", mode="auto", strategy="merge")
    assert store.share(share.id).strategy == "merge" and store.shares(contact.pub)[0].mode == "auto"
    store.update_share(share.id, status="synced", last_sync=12.0)
    assert store.share(share.id).status == "synced"
    with pytest.raises(ValueError):
        store.update_share(share.id, strategy="inconnue")
    with pytest.raises(ValueError):
        store.add_share(contact.pub, "x", "n", mode="inconnu")
    with pytest.raises(ValueError):
        store.share_state_dir("../evil")
    assert store.share_state_dir(share.id).is_dir()
    store.remove_contact(contact.pub)
    assert store.shares() == [] and store.contacts() == []


def test_settings_defaults_and_bad_values(store):
    assert store.settings()["enabled"] is False and store.settings()["port"] == 47830
    store.set_settings(enabled=True, port=47999, inconnu=1)
    assert store.settings()["enabled"] is True and store.settings()["port"] == 47999 and "inconnu" not in store.settings()
    (store.dir / "settings.json").write_text('{"port": "x", "enabled": true}')
    assert store.settings()["port"] == 47830


def test_chat_history_is_private_and_bounded(store, bob):
    pub = bob.public.hex()
    store.append_chat(pub, False, "salut")
    store.append_chat(pub, True, "ça va ?")
    assert [(m["out"], m["text"]) for m in store.chat(pub)] == [(False, "salut"), (True, "ça va ?")]
    assert (store.dir / "chat" / f"{pub}.jsonl").stat().st_mode & 0o077 == 0
    for _ in range(5200):
        store.append_chat(pub, False, "x" * 100)
    assert len(store.chat(pub, limit=10000)) <= 5000
    store.clear_chat(pub)
    assert store.chat(pub) == []
    with pytest.raises(ValueError):
        store.append_chat("../../etc/passwd", False, "x")


def test_files_are_private_and_damage_is_tolerated(store, bob):
    store.add_contact(bob.string, "Bob")
    assert (store.dir / "contacts.json").stat().st_mode & 0o077 == 0
    (store.dir / "contacts.json").write_text("{cassé")
    assert store.contacts() == []
    (store.dir / "shares.json").write_text("[1,2,3]")
    assert store.shares() == []
    assert os.name != "posix" or (store.dir.stat().st_mode & 0o077) == 0
