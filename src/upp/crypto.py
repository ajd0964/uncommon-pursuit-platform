"""Encryption of secrets at rest (AES-256-GCM with a rotating key ring).

A sealed value is laid out as

    b"UPE1" | key-id length (1 byte) | key id (ASCII) | nonce (12 bytes) | ciphertext+tag

and is bound to the record it belongs to through the associated data, so a sealed value
copied onto another row will not open. The database refuses any value in a sealed column
that does not start with the b"UPE1" marker, so plaintext cannot be written by mistake.

Keys come from the secret store as `UPP_DATA_KEYS`: a comma-separated list of
`<key-id>:<base64 32-byte key>`. The first key seals; every key listed opens, so a key is
rotated by putting a new one first, re-sealing (`reseal`), then removing the old one.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from upp.config import SecretMissing, get_secret, is_production

MARKER = b"UPE1"
_NONCE = 12

# Development and test only: a fixed, published key, so local runs need no setup. It is
# refused in production by is_production() below.
_DEV_KEYS = "dev:" + base64.b64encode(b"uncommon-pursuit-dev-key-32bytes").decode()


class SealError(ValueError):
    """A sealed value is malformed, under an unknown key, or bound to another record."""


@dataclass(frozen=True)
class KeyRing:
    active: str
    keys: dict[str, bytes]

    @classmethod
    def parse(cls, spec: str) -> KeyRing:
        keys: dict[str, bytes] = {}
        order: list[str] = []
        for item in (p.strip() for p in spec.split(",") if p.strip()):
            kid, _, b64 = item.partition(":")
            kid = kid.strip()
            if not kid or not kid.isascii() or len(kid) > 32 or not b64:
                raise SecretMissing(f"UPP_DATA_KEYS entry {kid!r} is not <id>:<base64 key>")
            key = base64.b64decode(b64)
            if len(key) != 32:
                raise SecretMissing(f"UPP_DATA_KEYS key {kid!r} is not 32 bytes")
            if kid in keys:
                raise SecretMissing(f"UPP_DATA_KEYS lists key {kid!r} twice")
            keys[kid] = key
            order.append(kid)
        if not order:
            raise SecretMissing("UPP_DATA_KEYS holds no key")
        return cls(active=order[0], keys=keys)


@lru_cache(maxsize=1)
def _ring_for(spec: str) -> KeyRing:
    return KeyRing.parse(spec)


def key_ring() -> KeyRing:
    spec = get_secret("DATA_KEYS")
    if spec is None:
        if is_production():
            raise SecretMissing("UPP_DATA_KEYS must be set outside development and test")
        spec = _DEV_KEYS
    ring = _ring_for(spec)
    if is_production() and spec == _DEV_KEYS:
        raise SecretMissing("the published development key cannot be used in production")
    return ring


def seal(plaintext: bytes, *, bound_to: bytes, ring: KeyRing | None = None) -> bytes:
    ring = ring or key_ring()
    kid = ring.active.encode()
    nonce = os.urandom(_NONCE)
    body = AESGCM(ring.keys[ring.active]).encrypt(nonce, plaintext, bound_to)
    return MARKER + bytes([len(kid)]) + kid + nonce + body


def key_id(sealed: bytes) -> str:
    if not sealed.startswith(MARKER) or len(sealed) < len(MARKER) + 1:
        raise SealError("not a sealed value")
    n = sealed[len(MARKER)]
    return sealed[len(MARKER) + 1 : len(MARKER) + 1 + n].decode()


def open_sealed(sealed: bytes, *, bound_to: bytes, ring: KeyRing | None = None) -> bytes:
    ring = ring or key_ring()
    kid = key_id(sealed)
    start = len(MARKER) + 1 + len(kid.encode())
    nonce, body = sealed[start : start + _NONCE], sealed[start + _NONCE :]
    key = ring.keys.get(kid)
    if key is None:
        raise SealError(f"sealed under key {kid!r}, which the key ring does not hold")
    try:
        return AESGCM(key).decrypt(nonce, body, bound_to)
    except Exception as exc:  # InvalidTag: tampered, or bound to another record
        raise SealError("sealed value does not open for this record") from exc


def reseal(sealed: bytes, *, bound_to: bytes, ring: KeyRing | None = None) -> bytes | None:
    """The value sealed under the active key, or None if it already is."""
    ring = ring or key_ring()
    if key_id(sealed) == ring.active:
        return None
    return seal(open_sealed(sealed, bound_to=bound_to, ring=ring), bound_to=bound_to, ring=ring)
