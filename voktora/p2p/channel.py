"""
Voktora — p2p.channel
Canal chiffré de bout en bout entre deux utilisateurs.

Poignée de main (de type SIGMA, avec confidentialité persistante) :
  1. chacun envoie une clé éphémère X25519 ; le secret DH + le transcript donnent des clés de poignée de main ;
  2. le répondant prouve son identité (signature Ed25519 du transcript), puis l'initiateur prouve la sienne
     (signature du transcript ET des deux identités) : les identités sont chiffrées, donc non visibles d'un simple
     observateur, et une signature d'une session ne peut pas être rejouée dans une autre ;
  3. les clés de session sont dérivées en liant les deux identités ; le répondant confirme par un message chiffré.
Ensuite chaque message est un cadre AES-256-GCM (clé par sens, nonce = compteur) : ni rejeu, ni réordonnancement,
ni modification. Aucun serveur intermédiaire n'est nécessaire.

Ce protocole utilise des primitives standard de `cryptography`, mais n'a pas fait l'objet d'un audit indépendant.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
from collections.abc import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .identity import Identity, verify

MAGIC = b"VKP2P1\0\0"
MAX_FRAME = 2 * 1024 * 1024            # taille maximale d'un cadre chiffré
MAX_HANDSHAKE_FRAME = 4096             # avant authentification : très petit, pour ne pas laisser un inconnu allouer
HANDSHAKE_TIMEOUT = 10.0
IDLE_TIMEOUT = 120.0


class HandshakeError(Exception):
    """Poignée de main refusée : pair inconnu, signature invalide, protocole inattendu."""


class ChannelClosed(Exception):
    """Connexion fermée, expirée ou message invalide : la session est terminée."""


def _raw(public: X25519PublicKey) -> bytes:
    return public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks, remaining = [], count
    while remaining:
        try:
            block = sock.recv(min(remaining, 1 << 16))
        except (TimeoutError, OSError) as exc:
            raise ChannelClosed(str(exc) or "connexion perdue") from exc
        if not block:
            raise ChannelClosed("connexion fermée par le pair")
        chunks.append(block)
        remaining -= len(block)
    return b"".join(chunks)


def _nonce(counter: int) -> bytes:
    return b"\0\0\0\0" + struct.pack(">Q", counter)


class _Half:
    """Un sens de communication : une clé, un compteur."""

    def __init__(self, key: bytes, label: bytes):
        self._aead = AESGCM(key)
        self._label = label
        self.counter = 0

    def seal(self, plaintext: bytes) -> bytes:
        if self.counter >= 2**62:
            raise ChannelClosed("compteur épuisé")
        out = self._aead.encrypt(_nonce(self.counter), plaintext, self._label)
        self.counter += 1
        return out

    def open(self, ciphertext: bytes) -> bytes:
        try:
            out = self._aead.decrypt(_nonce(self.counter), ciphertext, self._label)
        except InvalidTag as exc:
            raise ChannelClosed("message altéré, rejoué ou hors d'ordre") from exc
        self.counter += 1
        return out


def _write_frame(sock: socket.socket, body: bytes) -> None:
    sock.sendall(struct.pack(">I", len(body)) + body)


def _read_frame(sock: socket.socket, limit: int) -> bytes:
    (length,) = struct.unpack(">I", _recv_exact(sock, 4))
    if length > limit:
        raise ChannelClosed("cadre trop grand")
    return _recv_exact(sock, length)


def _keys(shared: bytes, salt: bytes, info: bytes) -> tuple[bytes, bytes]:
    material = HKDF(algorithm=hashes.SHA256(), length=64, salt=salt, info=info).derive(shared)
    return material[:32], material[32:]


class Channel:
    """Canal authentifié et chiffré : `send(type, payload)` / `recv()`."""

    def __init__(self, sock: socket.socket, send: _Half, recv: _Half, peer_public: bytes, peer_name: str):
        self._sock = sock
        self._send, self._recv = send, recv
        self._send_lock = threading.Lock()
        self.peer_public = peer_public
        self.peer_name = peer_name
        self.closed = False
        sock.settimeout(IDLE_TIMEOUT)

    def send(self, kind: int, payload: bytes = b"") -> None:
        if not 0 <= kind < 256:
            raise ValueError("type de message invalide")
        with self._send_lock:
            if self.closed:
                raise ChannelClosed("canal fermé")
            try:
                _write_frame(self._sock, self._send.seal(bytes([kind]) + payload))
            except OSError as exc:
                self.close()
                raise ChannelClosed(str(exc)) from exc

    def recv(self, timeout: float | None = None) -> tuple[int, bytes]:
        if timeout is not None:
            self._sock.settimeout(timeout)
        try:
            body = self._recv.open(_read_frame(self._sock, MAX_FRAME))
        except ChannelClosed:
            self.close()
            raise
        finally:
            if timeout is not None and not self.closed:
                self._sock.settimeout(IDLE_TIMEOUT)
        if not body:
            self.close()
            raise ChannelClosed("message vide")
        return body[0], body[1:]

    def close(self) -> None:
        self.closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


AcceptPeer = Callable[[bytes, str], bool]


def _auth_message(role: bytes, transcript: bytes, *identities: bytes) -> bytes:
    return b"voktora-p2p-auth|" + role + b"|" + transcript + b"".join(identities)


def _pack_auth(identity: Identity, signature: bytes) -> bytes:
    return json.dumps({"pub": base64.b64encode(identity.public).decode(), "name": identity.name[:64],
                       "sig": base64.b64encode(signature).decode()}).encode()


def _unpack_auth(data: bytes) -> tuple[bytes, str, bytes]:
    try:
        doc = json.loads(data)
        public = base64.b64decode(doc["pub"], validate=True)
        signature = base64.b64decode(doc["sig"], validate=True)
        name = str(doc.get("name", ""))[:64]
    except (ValueError, KeyError, TypeError) as exc:
        raise HandshakeError("message d'authentification invalide") from exc
    if len(public) != 32 or len(signature) != 64:
        raise HandshakeError("message d'authentification invalide")
    return public, name, signature


def _handshake_initiator(sock: socket.socket, identity: Identity, expected_public: bytes) -> Channel:
    """Établit un canal vers un contact dont on connaît la clé publique (elle est vérifiée)."""
    try:
        sock.settimeout(HANDSHAKE_TIMEOUT)
        eph = X25519PrivateKey.generate()
        e_i = _raw(eph.public_key())
        sock.sendall(MAGIC + e_i)
        e_r = _recv_exact(sock, 32)
        transcript = hashlib.sha256(MAGIC + e_i + e_r).digest()
        shared = eph.exchange(X25519PublicKey.from_public_bytes(e_r))
        k_ir, k_ri = _keys(shared, transcript, b"voktora-p2p handshake")
        hs_send, hs_recv = _Half(k_ir, b"hs-i2r"), _Half(k_ri, b"hs-r2i")

        pub_r, name_r, sig_r = _unpack_auth(hs_recv.open(_read_frame(sock, MAX_HANDSHAKE_FRAME)))
        if pub_r != expected_public:
            raise HandshakeError("Ce n'est pas la personne attendue (clé publique différente de celle du contact).")
        if not verify(pub_r, sig_r, _auth_message(b"R", transcript)):
            raise HandshakeError("Signature du pair invalide.")
        pub_i = identity.public
        sig_i = identity.sign(_auth_message(b"I", transcript, pub_r, pub_i))
        _write_frame(sock, hs_send.seal(_pack_auth(identity, sig_i)))

        final = hashlib.sha256(transcript + pub_r + pub_i).digest()
        k_ir2, k_ri2 = _keys(shared, final, b"voktora-p2p session")
        send_half, recv_half = _Half(k_ir2, b"i2r"), _Half(k_ri2, b"r2i")
        if recv_half.open(_read_frame(sock, MAX_HANDSHAKE_FRAME)) != b"ok" + final:
            raise HandshakeError("Confirmation de session invalide.")
        return Channel(sock, send_half, recv_half, pub_r, name_r)
    except ChannelClosed as exc:
        raise HandshakeError(f"Poignée de main interrompue : {exc}") from exc
    except (ValueError, OSError) as exc:
        raise HandshakeError(f"Poignée de main échouée : {exc}") from exc


def _handshake_responder(sock: socket.socket, identity: Identity, accept: AcceptPeer) -> Channel:
    """Accepte un appelant ; `accept(clé_publique, nom)` décide s'il est un contact connu."""
    try:
        sock.settimeout(HANDSHAKE_TIMEOUT)
        hello = _recv_exact(sock, len(MAGIC) + 32)
        if hello[:len(MAGIC)] != MAGIC:
            raise HandshakeError("Protocole inconnu.")
        e_i = hello[len(MAGIC):]
        eph = X25519PrivateKey.generate()
        e_r = _raw(eph.public_key())
        sock.sendall(e_r)
        transcript = hashlib.sha256(MAGIC + e_i + e_r).digest()
        shared = eph.exchange(X25519PublicKey.from_public_bytes(e_i))
        k_ir, k_ri = _keys(shared, transcript, b"voktora-p2p handshake")
        hs_send, hs_recv = _Half(k_ri, b"hs-r2i"), _Half(k_ir, b"hs-i2r")

        _write_frame(sock, hs_send.seal(_pack_auth(identity, identity.sign(_auth_message(b"R", transcript)))))
        pub_i, name_i, sig_i = _unpack_auth(hs_recv.open(_read_frame(sock, MAX_HANDSHAKE_FRAME)))
        pub_r = identity.public
        if not verify(pub_i, sig_i, _auth_message(b"I", transcript, pub_r, pub_i)):
            raise HandshakeError("Signature du pair invalide.")
        if not accept(pub_i, name_i):
            raise HandshakeError("Pair inconnu : il n'est pas dans vos contacts.")

        final = hashlib.sha256(transcript + pub_r + pub_i).digest()
        k_ir2, k_ri2 = _keys(shared, final, b"voktora-p2p session")
        send_half, recv_half = _Half(k_ri2, b"r2i"), _Half(k_ir2, b"i2r")
        _write_frame(sock, send_half.seal(b"ok" + final))
        return Channel(sock, send_half, recv_half, pub_i, name_i)
    except ChannelClosed as exc:
        raise HandshakeError(f"Poignée de main interrompue : {exc}") from exc
    except (ValueError, OSError) as exc:
        raise HandshakeError(f"Poignée de main échouée : {exc}") from exc


def _closing_on_failure(inner):
    """Une poignée de main qui échoue ferme la connexion : l'autre côté est libéré tout de suite, rien ne fuit."""
    def run(sock, *args):
        try:
            return inner(sock, *args)
        except BaseException:
            try:
                sock.close()
            except OSError:
                pass
            raise
    run.__doc__ = inner.__doc__
    run.__name__ = inner.__name__.lstrip("_")
    return run


handshake_initiator = _closing_on_failure(_handshake_initiator)
handshake_responder = _closing_on_failure(_handshake_responder)
