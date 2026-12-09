"""Sealed person facts (decision 0052; Ara's ruling 2026-12-09).

Rent Manager holds three fields that stand for a protected class: date of birth (age,
familial status), SSI payment (disability, source of income) and primary language
(national origin). They are carried, but sealed: AES-256-GCM under the vault key ring,
bound to the row, in vault.person_fact, which only the role upp_vault can read. No
leasing, screening, pricing, messaging or AI path reads them; none imports this module
(tests/test_fair_housing.py checks). A fact is opened only for a listed reason, and every
sealing and opening is logged. A correction is a new sealing; the latest one stands.

Housing for older persons never needs a date of birth: it is verified yes/no
(fairhousing.age_verification).
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.crypto import open_sealed, seal
from upp.payments.vault import vault_ring

FACTS = ("date_of_birth", "ssi_payment", "primary_language")
OPEN_REASONS = {
    "resident_request": "the resident asked to see or correct their own record",
    "legal_process": "a subpoena, court order or agency demand, on counsel's direction",
    "counsel_review": "counsel's review of a fair housing complaint or audit",
}


class SealedRefused(ValueError):
    """The fact or reason is not one the platform keeps or opens for."""


def _bound(fact_id: uuid.UUID, party_id: uuid.UUID, fact: str) -> bytes:
    return f"{fact_id}:{party_id}:{fact}".encode()


def seal_fact(engine: Engine, party_id: uuid.UUID, fact: str, value: str, source: str) -> uuid.UUID:
    if fact not in FACTS:
        raise SealedRefused(f"{fact!r} is not a sealed person fact")
    if not value.strip():
        raise SealedRefused("an empty value is not sealed; it is simply not recorded")
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL ROLE upp_vault"))
        fact_id = conn.execute(text("SELECT governance.uuid_v7()")).scalar_one()
        sealed = seal(value.encode(), bound_to=_bound(fact_id, party_id, fact), ring=vault_ring())
        conn.execute(
            text(
                "INSERT INTO vault.person_fact (id, party_id, fact, sealed_value, source) "
                "VALUES (:i, :p, :f, :s, :src)"
            ),
            {"i": fact_id, "p": party_id, "f": fact, "s": sealed, "src": source},
        )
        conn.execute(
            text(
                "INSERT INTO vault.person_fact_event (fact_id, action, reason) "
                "VALUES (:i, 'sealed', :r)"
            ),
            {"i": fact_id, "r": source},
        )
    return fact_id


def open_fact(engine: Engine, party_id: uuid.UUID, fact: str, reason: str) -> str | None:
    """The latest sealed value, opened only for a listed reason. Logged every time."""
    if reason not in OPEN_REASONS:
        raise SealedRefused(f"sealed facts are opened only for: {', '.join(OPEN_REASONS)}")
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL ROLE upp_vault"))
        row = conn.execute(
            text(
                "SELECT id, sealed_value FROM vault.person_fact WHERE party_id = :p "
                "AND fact = :f ORDER BY sealed_at DESC, id DESC LIMIT 1"
            ),
            {"p": party_id, "f": fact},
        ).first()
        if row is None:
            return None
        conn.execute(
            text(
                "INSERT INTO vault.person_fact_event (fact_id, action, reason) "
                "VALUES (:i, 'opened', :r)"
            ),
            {"i": row.id, "r": reason},
        )
    return open_sealed(
        bytes(row.sealed_value), bound_to=_bound(row.id, party_id, fact), ring=vault_ring()
    ).decode()
