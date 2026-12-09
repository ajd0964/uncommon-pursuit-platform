"""Password hashing, password policy and time-based one-time passwords (RFC 6238), standard
library only (decision 0062).

Passwords are hashed with PBKDF2-HMAC-SHA256 (NIST SP 800-132), the password-hashing scheme
with FIPS 140-validated implementations, at 600,000 iterations, the work factor OWASP's
Password Storage Cheat Sheet gives where FIPS 140 compliance is required. Hashes made before
decision 0062 used scrypt, which is not a FIPS-approved algorithm; they still verify, and a
successful sign-in re-hashes them (`needs_rehash`), so the old scheme leaves the database as
people sign in.

The policy follows NIST SP 800-63B-4 section 3.1.1.2: at least 15 characters (the floor for
a password used on its own, applied to everyone), at least 64 accepted, no composition rules,
and the whole password checked against values that are commonly used, expected or tied to the
account.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time
from functools import lru_cache
from pathlib import Path

PBKDF2_ITERATIONS = 600_000
_LEN = 32
# scrypt parameters of hashes written before decision 0062 (verification only).
_SCRYPT_R, _SCRYPT_P = 8, 1

MIN_LENGTH = 15
MAX_LENGTH = 256
SERVICE_WORDS = ("uncommonpursuit", "theuncommonpursuit", "tirequities", "kingsbrook")


def hash_password(password: str, *, n: int = PBKDF2_ITERATIONS) -> str:
    """The stored form: $pbkdf2-sha256$<iterations>$<salt>$<digest>. `n` is the iteration
    count; tests pass a small one for speed."""
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, n, _LEN)
    return (
        f"$pbkdf2-sha256${n}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        _, scheme, n, salt, digest = stored.split("$")
        cost = int(n)
        expected = base64.b64decode(digest)
        raw_salt = base64.b64decode(salt)
    except ValueError:
        return False
    if scheme == "pbkdf2-sha256":
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), raw_salt, cost, len(expected))
    elif scheme == "scrypt":
        actual = hashlib.scrypt(
            password.encode(),
            salt=raw_salt,
            n=cost,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
            maxmem=2**26,
        )
    else:
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str, *, n: int = PBKDF2_ITERATIONS) -> bool:
    """True when a stored hash is not PBKDF2-HMAC-SHA256 at the current work factor or more."""
    parts = stored.split("$")
    if len(parts) != 5 or parts[1] != "pbkdf2-sha256":
        return True
    try:
        return int(parts[2]) < n
    except ValueError:
        return True


@lru_cache(maxsize=1)
def _blocklist() -> frozenset[str]:
    path = Path(__file__).with_name("password_blocklist.txt")
    return frozenset(
        _normal(line)
        for line in path.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )


def _normal(value: str) -> str:
    return "".join(value.lower().split())


def _repeats_a_short_pattern(value: str) -> bool:
    """True for values such as 'aaaaaaaaaaaaaaa' or 'abcabcabcabcabc'."""
    for size in range(1, 5):
        unit = value[:size]
        if unit and unit * (len(value) // size) + unit[: len(value) % size] == value:
            return True
    return False


def _is_a_run(value: str) -> bool:
    """True for keyboard or counting runs such as '123456789012345'."""
    runs = (
        "0123456789" * 3,
        "1234567890" * 3,
        "abcdefghijklmnopqrstuvwxyz",
        "qwertyuiopasdfghjklzxcvbnm",
    )
    return any(value in r or value in r[::-1] for r in runs)


def password_problems(password: str, *, login: str = "") -> list[str]:
    """Why a new password is refused, in words the person reads; empty if it is accepted."""
    problems: list[str] = []
    if len(password) < MIN_LENGTH:
        problems.append(
            f"Use at least {MIN_LENGTH} characters. A short sentence you will remember works well."
        )
    if len(password) > MAX_LENGTH:
        problems.append(f"Use no more than {MAX_LENGTH} characters.")
    norm = _normal(password)
    local = _normal(login.split("@", 1)[0]) if login else ""
    context = {w for w in (_normal(login), local, *SERVICE_WORDS) if w}
    if norm in _blocklist() or _repeats_a_short_pattern(norm) or _is_a_run(norm):
        problems.append("That password is too common to protect the account. Choose another.")
    elif norm in context:
        problems.append("A password cannot be your sign-in name or the name of the service.")
    return problems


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
