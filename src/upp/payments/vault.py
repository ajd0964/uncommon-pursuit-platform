"""The card vault (decision 0034): card numbers in, tokens out.

A card number is checked (digits, length, the Luhn check digit, not expired), sealed with
AES-256-GCM under the vault's own key ring (UPP_VAULT_KEYS, never the platform's data keys)
and bound to its token, so a sealed number copied to another row will not open. Every
database step runs as the role upp_vault, the only role that can read the vault; every
sealing and every opening is written to vault.access_event. The security code is checked for
shape and then dropped: it is never stored, sealed or otherwise.

What the rest of the platform may know about a card (brand, debit or credit, last four,
expiry) comes from vault.card_facts() and vault.cards_for(), which never return the number.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from upp.config import SecretMissing, get_secret, is_production
from upp.crypto import KeyRing, open_sealed, seal

# Development and test only, refused in production like the platform's own dev key.
_DEV_VAULT_KEYS = "vdev:" + base64.b64encode(b"uncommon-pursuit-vault-dev-key32").decode()
_DEV_FINGERPRINT = "uncommon-pursuit-vault-fingerprint-dev"


class CardRefused(ValueError):
    """The card cannot be accepted; the message says why in the household's words."""


@dataclass(frozen=True)
class CardFacts:
    token: str
    party_id: uuid.UUID
    brand: str
    funding: str
    last4: str
    exp_month: int
    exp_year: int
    removed: bool


@lru_cache(maxsize=4)
def _ring(spec: str) -> KeyRing:
    return KeyRing.parse(spec)


def vault_ring() -> KeyRing:
    spec = get_secret("VAULT_KEYS")
    if spec is None:
        if is_production():
            raise SecretMissing("UPP_VAULT_KEYS must be set outside development and test")
        spec = _DEV_VAULT_KEYS
    if is_production() and spec == _DEV_VAULT_KEYS:
        raise SecretMissing("the published development vault key cannot be used in production")
    return _ring(spec)


def _fingerprint_key() -> bytes:
    key = get_secret("VAULT_FINGERPRINT_KEY")
    if key is None:
        if is_production():
            raise SecretMissing("UPP_VAULT_FINGERPRINT_KEY must be set outside development")
        key = _DEV_FINGERPRINT
    return key.encode()


def fingerprint(pan: str) -> str:
    """The same card gives the same fingerprint, so repeats can be counted without the
    number; the fingerprint cannot be reversed without the vault's key."""
    return hmac.new(_fingerprint_key(), pan.encode(), hashlib.sha256).hexdigest()


def luhn_ok(pan: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(pan)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def brand_of(pan: str) -> str | None:
    """The card brand from its leading digits (the networks' published ranges)."""
    if pan.startswith("4"):
        return "Visa"
    two, four = int(pan[:2]), int(pan[:4])
    if 51 <= two <= 55 or 2221 <= four <= 2720:
        return "Mastercard"
    if two in (34, 37):
        return "American Express"
    if pan.startswith("6011") or two == 65 or 644 <= int(pan[:3]) <= 649:
        return "Discover"
    return None


def clean(pan: str) -> str:
    return "".join(ch for ch in pan if ch not in " -")


def check_card(pan: str, exp_month: int, exp_year: int, cvc: str, today: date) -> str:
    """The cleaned number if the card can be accepted; otherwise CardRefused."""
    pan = clean(pan)
    if not pan.isdigit() or not 13 <= len(pan) <= 19 or not luhn_ok(pan):
        raise CardRefused("That card number is not right. Please check it.")
    if brand_of(pan) is None:
        raise CardRefused("We take Visa, Mastercard, American Express and Discover.")
    if exp_year < 100:
        exp_year += 2000
    if not 1 <= exp_month <= 12 or (exp_year, exp_month) < (today.year, today.month):
        raise CardRefused("That card has expired or its date is not right.")
    if not cvc.isdigit() or len(cvc) not in (3, 4):
        raise CardRefused("Please enter the 3 or 4 digit security code.")
    return pan


def _as_vault(conn: Connection) -> None:
    conn.execute(text("SET LOCAL ROLE upp_vault"))


def _log(conn: Connection, token: str, action: str, purpose: str) -> None:
    conn.execute(
        text("INSERT INTO vault.access_event (token, action, purpose) VALUES (:t, :a, :p)"),
        {"t": token, "a": action, "p": purpose},
    )


def tokenize(
    engine: Engine,
    *,
    party_id: uuid.UUID,
    pan: str,
    exp_month: int,
    exp_year: int,
    cvc: str,
    funding: str,
    today: date,
    save: bool = False,
) -> str:
    """Seal a card and return its token. The security code is checked, then dropped."""
    pan = check_card(pan, exp_month, exp_year, cvc, today)
    exp_year = exp_year + 2000 if exp_year < 100 else exp_year
    token = "tok_v_" + secrets.token_urlsafe(18)
    sealed = seal(pan.encode(), bound_to=token.encode(), ring=vault_ring())
    with engine.begin() as conn:
        _as_vault(conn)
        conn.execute(
            text(
                "INSERT INTO vault.card (token, party_id, sealed_pan, fingerprint, brand, "
                "funding, last4, exp_month, exp_year, saved) VALUES (:t, :p, :s, :f, :b, "
                ":fu, :l, :m, :y, :sv)"
            ),
            {
                "t": token,
                "p": party_id,
                "s": sealed,
                "f": fingerprint(pan),
                "b": brand_of(pan),
                "fu": "debit" if funding == "debit" else "credit",
                "l": pan[-4:],
                "m": exp_month,
                "y": exp_year,
                "sv": save,
            },
        )
        _log(conn, token, "sealed", "card entered by the household")
    return token


def open_card(engine: Engine, token: str, purpose: str) -> str:
    """The card number, for sending to the processor only. Logged every time."""
    with engine.begin() as conn:
        _as_vault(conn)
        row = conn.execute(
            text("SELECT sealed_pan, removed_at FROM vault.card WHERE token = :t"), {"t": token}
        ).first()
        if row is None or row.removed_at is not None:
            raise CardRefused("That card is no longer on file.")
        _log(conn, token, "opened", purpose)
    return open_sealed(bytes(row.sealed_pan), bound_to=token.encode(), ring=vault_ring()).decode()


def card_facts(conn: Connection, token: str) -> CardFacts | None:
    row = conn.execute(text("SELECT * FROM vault.card_facts(:t)"), {"t": token}).mappings().first()
    if row is None:
        return None
    return CardFacts(token=token, **dict(row))


def card_fingerprint(engine: Engine, token: str) -> str | None:
    with engine.begin() as conn:
        _as_vault(conn)
        return conn.execute(
            text("SELECT fingerprint FROM vault.card WHERE token = :t"), {"t": token}
        ).scalar()


def saved_cards(conn: Connection, party_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text("SELECT * FROM vault.cards_for(:p) WHERE saved"), {"p": party_id}
        ).mappings()
    ]


def remove(engine: Engine, token: str, party_id: uuid.UUID) -> bool:
    """The household takes a saved card off file. The sealed number stays for the record of
    payments already made, but can no longer be opened."""
    with engine.begin() as conn:
        _as_vault(conn)
        done = conn.execute(
            text(
                "UPDATE vault.card SET removed_at = clock_timestamp() WHERE token = :t "
                "AND party_id = :p AND removed_at IS NULL"
            ),
            {"t": token, "p": party_id},
        ).rowcount
        if done:
            _log(conn, token, "removed", "removed by the household")
    return bool(done)
