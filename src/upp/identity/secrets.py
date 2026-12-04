"""Password hashing (scrypt) and time-based one-time passwords (RFC 6238), standard
library only."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time

# scrypt cost: n=2**15, r=8, p=1 (about 32 MiB per hash), per OWASP's current guidance.
_N, _R, _P, _LEN = 2**15, 8, 1, 32


def hash_password(password: str, *, n: int = _N) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=_R, p=_P, dklen=_LEN, maxmem=2**26)
    return f"$scrypt${n}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, scheme, n, salt, digest = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    expected = base64.b64decode(digest)
    actual = hashlib.scrypt(
        password.encode(),
        salt=base64.b64decode(salt),
        n=int(n),
        r=_R,
        p=_P,
        dklen=len(expected),
        maxmem=2**26,
    )
    return hmac.compare_digest(actual, expected)


STEP_SECONDS = 30


def new_totp_secret() -> bytes:
    return os.urandom(20)


def totp_step(at: float | None = None) -> int:
    return int((time.time() if at is None else at) // STEP_SECONDS)


def totp(secret: bytes, step: int, digits: int = 6, algorithm: str = "sha1") -> str:
    mac = hmac.new(secret, struct.pack(">Q", step), algorithm).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits
    return str(code).zfill(digits)


def match_totp(
    secret: bytes, code: str, *, at: float | None = None, window: int = 1, after_step: int = -1
) -> int | None:
    """The step a code matches within +/- window steps of now and later than after_step
    (so a code is never accepted twice), or None."""
    now = totp_step(at)
    for step in range(now - window, now + window + 1):
        if step > after_step and hmac.compare_digest(totp(secret, step, len(code)), code):
            return step
    return None


def provisioning_uri(secret: bytes, account: str, issuer: str = "The Uncommon Pursuit") -> str:
    from urllib.parse import quote

    label = quote(f"{issuer}:{account}")
    key = base64.b32encode(secret).decode().rstrip("=")
    return f"otpauth://totp/{label}?secret={key}&issuer={quote(issuer)}"
