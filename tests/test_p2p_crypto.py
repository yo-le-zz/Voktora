"""Identité et canal chiffré : authentification mutuelle, pas de rejeu, pas de falsification."""

from __future__ import annotations

import socket
import struct
import threading

import pytest
from p2p import channel
from p2p.channel import ChannelClosed, HandshakeError
from p2p.identity import Identity, IdentityError, decode_identity, safety_number


def _pair(alice: Identity, bob: Identity, expected=None, accept=None, tamper=None):
    """Poignée de main réelle sur une paire de sockets ; renvoie (canal d'Alice, canal de Bob) ou lève l'erreur."""
    a, b = socket.socketpair()
    if tamper:
        a, b = tamper(a, b)
    out: dict = {}

    def responder():
        try:
            out["bob"] = channel.handshake_responder(b, bob, accept or (lambda pub, name: pub == alice.public))
        except Exception as exc:                                           # noqa: BLE001
            out["bob_error"] = exc
            b.close()

    thread = threading.Thread(target=responder)
    thread.start()
    try:
        chan_a = channel.handshake_initiator(a, alice, expected if expected is not None else bob.public)
    finally:
        thread.join(5)
    if "bob_error" in out:
        raise out["bob_error"]
    return chan_a, out["bob"]


@pytest.fixture
def alice():
    return Identity.generate("Alice")


@pytest.fixture
def bob():
    return Identity.generate("Bob")


# ── identité ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_identity_string_round_trip_and_tolerates_wrapping(alice):
    text = alice.string
    assert text.startswith("voktora-id1:") and decode_identity(text) == alice.public
    wrapped = "\n  ".join(text[i:i + 20] for i in range(0, len(text), 20)).upper().replace("VOKTORA-ID1:", "voktora-id1:")
    assert decode_identity(wrapped) == alice.public


@pytest.mark.parametrize("mutate", [
    lambda t: t[:-3] + ("aaa" if not t.endswith("aaa") else "bbb"),     # faute de frappe
    lambda t: t[:-6],                                                    # tronquée
    lambda t: t + "ab",                                                  # trop longue
    lambda t: "autre-id1:" + t.split(":")[1],
    lambda t: "voktora-id1:" + "!" * 40,
    lambda t: "",
])
def test_bad_identity_strings_are_rejected(alice, mutate):
    with pytest.raises(IdentityError):
        decode_identity(mutate(alice.string))


def test_safety_number_is_symmetric_and_distinct(alice, bob):
    assert safety_number(alice.public, bob.public) == safety_number(bob.public, alice.public)
    assert len(safety_number(alice.public, bob.public).split()) == 6
    assert safety_number(alice.public, bob.public) != safety_number(alice.public, Identity.generate().public)


def test_identity_is_persisted_privately(tmp_path):
    path = tmp_path / "p2p" / "identity.json"
    first = Identity.load_or_create(path, "Alice")
    again = Identity.load_or_create(path)
    assert again.public == first.public and again.name == "Alice"
    assert path.stat().st_mode & 0o077 == 0
    path.write_text("{cassé")
    assert Identity.load_or_create(path).public != first.public          # fichier illisible : nouvelle identité


# ── poignée de main et canal ─────────────────────────────────────────────────────────────────────────────────────

def test_mutual_authentication_and_messages(alice, bob):
    a, b = _pair(alice, bob)
    assert a.peer_public == bob.public and a.peer_name == "Bob"
    assert b.peer_public == alice.public and b.peer_name == "Alice"
    a.send(1, b"bonjour")
    assert b.recv() == (1, b"bonjour")
    b.send(2, b"")
    assert a.recv() == (2, b"")
    for i in range(50):
        a.send(7, bytes([i]) * 1000)
        assert b.recv() == (7, bytes([i]) * 1000)
    a.close()
    with pytest.raises(ChannelClosed):
        b.recv()


def test_sessions_use_different_keys(alice, bob):
    first = _pair(alice, bob)
    second = _pair(alice, bob)
    assert first[0]._send._aead is not second[0]._send._aead


def test_wrong_expected_peer_is_refused(alice, bob):
    with pytest.raises(HandshakeError, match="pas la personne attendue"):
        _pair(alice, bob, expected=Identity.generate().public)


def test_unknown_caller_is_refused_by_the_responder(alice, bob):
    with pytest.raises((HandshakeError, ChannelClosed)):
        _pair(alice, bob, accept=lambda pub, name: False)


def test_impostor_cannot_answer_for_bob(alice, bob):
    mallory = Identity.generate("Bob")                      # même nom, autre clé
    with pytest.raises(HandshakeError):
        _pair(alice, mallory, expected=bob.public)


def test_garbage_and_wrong_protocol_do_not_crash_the_responder(bob):
    for junk in (b"", b"GET / HTTP/1.1\r\n\r\n" + b"x" * 40, b"\0" * 40, channel.MAGIC + b"\1" * 32 + b"junk"):
        a, b = socket.socketpair()
        a.sendall(junk)
        a.shutdown(socket.SHUT_WR)
        with pytest.raises((HandshakeError, ChannelClosed)):
            channel.handshake_responder(b, bob, lambda *_: True)
        a.close()
        b.close()


class _Tap:
    """Intercepte et modifie les octets d'une direction (attaquant actif entre les deux)."""

    def __init__(self, a, b, mutate):
        self.client, self._to_server = a, b
        self.mutate = mutate


def _relay_pair(mutate_to_server=None, mutate_to_client=None):
    """Deux paires de sockets reliées par un relais qui peut modifier les octets."""
    client, relay_c = socket.socketpair()
    relay_s, server = socket.socketpair()

    def pump(src, dst, mutate):
        index = 0
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                if mutate:
                    data = mutate(index, data)
                    index += 1
                if data is not None:
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=pump, args=(relay_c, relay_s, mutate_to_server), daemon=True).start()
    threading.Thread(target=pump, args=(relay_s, relay_c, mutate_to_client), daemon=True).start()
    return client, server


def _handshake_through(alice, bob, **mutations):
    client, server = _relay_pair(**mutations)
    out = {}

    def responder():
        try:
            out["bob"] = channel.handshake_responder(server, bob, lambda *_: True)
        except Exception as exc:                                           # noqa: BLE001
            out["err"] = exc

    t = threading.Thread(target=responder)
    t.start()
    try:
        chan = channel.handshake_initiator(client, alice, bob.public)
    finally:
        t.join(5)
    return chan, out


def test_flipped_bit_during_handshake_fails(alice, bob):
    def flip(index, data):
        return data[:-1] + bytes([data[-1] ^ 1]) if index == 1 else data
    with pytest.raises(HandshakeError):
        chan, out = _handshake_through(alice, bob, mutate_to_client=flip)


def test_tampered_application_frame_is_detected(alice, bob):
    a, b = _pair(alice, bob)
    a.send(1, b"secret")
    # on relit le cadre brut côté Bob, on le modifie et on le réinjecte
    raw = channel._read_frame(b._sock, channel.MAX_FRAME)
    corrupted = raw[:-1] + bytes([raw[-1] ^ 0xFF])
    c, d = socket.socketpair()
    c.sendall(struct.pack(">I", len(corrupted)) + corrupted)
    b._sock = d
    with pytest.raises(ChannelClosed):
        b.recv()


def test_replayed_and_reordered_frames_are_rejected(alice, bob, monkeypatch):
    a, b = _pair(alice, bob)
    captured = []
    real = channel._write_frame
    monkeypatch.setattr(channel, "_write_frame", lambda sock, body: (captured.append(body), real(sock, body))[1])
    a.send(1, b"un")
    a.send(1, b"deux")
    monkeypatch.undo()
    assert b.recv() == (1, b"un") and b.recv() == (1, b"deux")
    c, d = socket.socketpair()
    c.sendall(struct.pack(">I", len(captured[0])) + captured[0])           # rejeu du premier cadre
    b._sock = d
    with pytest.raises(ChannelClosed):
        b.recv()
    # même cadre dans le désordre : le 2e cadre, présenté avant le 1er, est refusé
    a2, b2 = _pair(alice, bob)
    frames = []
    monkeypatch.setattr(channel, "_write_frame", lambda sock, body: frames.append(body))
    a2.send(1, b"A")
    a2.send(1, b"B")
    monkeypatch.undo()
    e, f = socket.socketpair()
    e.sendall(struct.pack(">I", len(frames[1])) + frames[1])
    b2._sock = f
    with pytest.raises(ChannelClosed):
        b2.recv()


def test_oversized_frame_is_refused_without_allocating(alice, bob):
    a, b = _pair(alice, bob)
    a._sock.sendall(struct.pack(">I", channel.MAX_FRAME + 1))
    with pytest.raises(ChannelClosed):
        b.recv()


def test_no_plaintext_on_the_wire(alice, bob):
    seen = []

    def spy(index, data):
        seen.append(data)
        return data
    client, server = _relay_pair(spy, spy)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("bob", channel.handshake_responder(server, bob, lambda *_: True)))
    t.start()
    chan = channel.handshake_initiator(client, alice, bob.public)
    t.join(5)
    chan.send(1, b"MOT-DE-PASSE-TRES-SECRET")
    out["bob"].recv()
    wire = b"".join(seen)
    assert b"MOT-DE-PASSE-TRES-SECRET" not in wire and b"Alice" not in wire and b"Bob" not in wire
