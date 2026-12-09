"""A household's payment methods on file (decision 0053): saved cards (the card vault,
decision 0034) and bank accounts.

A bank account number is sealed in the vault under the vault's own key ring, exactly as a
vendor's is (decision 0050); the platform keeps only the token, the routing number, the last
four digits, the account type and the name on the account.

Before a bank account is used it is validated, as Nacha requires for every WEB debit "prior to
its first use and before any change to the account number" (Supplementing Fraud Detection
Standards for WEB Debits, nacha.org, read 2026-12-09). Validation is by micro-entries: two
credits under $1 sent with the description ACCTVERIFY, and an offsetting debit for their sum
so the household is never out of pocket (Nacha Micro-Entries rule, read 2026-12-09). The
household types the two amounts back. Only a keyed hash of the amounts is kept, three wrong
answers fail the account, and a changed account is a new account, validated again.

The micro-entries are simulated until a bank originates for the community; the portal shows
the amounts in a demonstration so the path can be walked end to end.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from upp.payables import bank as vault_bank
from upp.payables.bank import BankRefused
from upp.payments.vault import _fingerprint_key, fingerprint

ATTEMPTS = 3
STATUS_WORDS = {
    "pending": "Waiting for you to confirm two small deposits",
    "verified": "Ready to use",
    "failed": "Could not be confirmed",
    "removed": "Removed",
}


@dataclass(frozen=True)
class MicroEntries:
    """The two test credits sent to a new account (simulated: no money moves)."""

    first: Decimal
    second: Decimal


def _hash(token: str, first: Decimal, second: Decimal) -> str:
    pair = ",".join(sorted(f"{x:.2f}" for x in (first, second)))
    return hmac.new(_fingerprint_key(), f"{token}:{pair}".encode(), hashlib.sha256).hexdigest()


def demonstration_amounts(token: str) -> MicroEntries:
    """The amounts the simulated bank sends: fixed by the token, so the demonstration can show
    them again on the confirm screen without storing them. A real bank chooses them itself."""
    digest = hashlib.sha256(("acctverify:" + token).encode()).digest()
    first = Decimal(digest[0] % 89 + 10) / 100
    second = Decimal(digest[1] % 89 + 10) / 100
    if second == first:
        second += Decimal("0.01")
    return MicroEntries(first, second)


def event(conn, *, property_id, party_id, subject: str, ref: str, kind: str, detail=None) -> None:
    conn.execute(
        text(
            "INSERT INTO payments.method_event (property_id, party_id, subject, ref, kind, "
            "detail) VALUES (:p, :pa, :s, :r, :k, :d)"
        ),
        {"p": property_id, "pa": party_id, "s": subject, "r": ref, "k": kind, "d": detail},
    )


def add_bank_account(
    engine: Engine,
    *,
    property_id: uuid.UUID,
    party_id: uuid.UUID,
    routing: str,
    account: str,
    account_type: str,
    holder_name: str,
    today: date,
) -> str:
    """Seal the account, send the two micro-entries and return the token. The account cannot
    be drawn until the household confirms the amounts. The same account twice is refused."""
    clean_routing, clean_account = vault_bank.check(routing, account)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL ROLE upp_vault"))
        held = conn.execute(
            text(
                "SELECT token FROM vault.bank_account WHERE party_id = :p AND fingerprint = :f "
                "AND removed_at IS NULL"
            ),
            {"p": party_id, "f": fingerprint("bank:" + clean_routing + ":" + clean_account)},
        ).scalars()
        held = list(held)
    if held:
        raise BankRefused("That account is already on file.")
    token = vault_bank.tokenize(
        engine,
        party_id=party_id,
        routing=routing,
        account=account,
        account_type=account_type,
        holder_name=holder_name,
        purpose="household bank account entered",
    )
    sent = demonstration_amounts(token)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO payments.bank_method (token, property_id, party_id, check_hash, "
                "sent_on) VALUES (:t, :p, :pa, :h, :s)"
            ),
            {
                "t": token,
                "p": property_id,
                "pa": party_id,
                "h": _hash(token, sent.first, sent.second),
                "s": today,
            },
        )
        event(
            conn,
            property_id=property_id,
            party_id=party_id,
            subject="bank",
            ref=token,
            kind="added",
            detail="Two ACCTVERIFY micro-entries sent (simulated)",
        )
    return token


def _amount(value: str) -> Decimal | None:
    raw = (value or "").strip().replace("$", "")
    if raw.isdigit() and len(raw) <= 2:
        raw = "0." + raw.zfill(2)
    try:
        d = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return d if Decimal(0) < d < Decimal(1) else None


def confirm(engine: Engine, token: str, party_id: uuid.UUID, first: str, second: str) -> str:
    """The household types the two amounts back. Returns the account's status afterwards:
    verified, pending (a wrong answer with tries left) or failed."""
    a, b = _amount(first), _amount(second)
    with engine.begin() as conn:
        m = (
            conn.execute(
                text(
                    "SELECT * FROM payments.bank_method WHERE token = :t AND party_id = :p "
                    "FOR UPDATE"
                ),
                {"t": token, "p": party_id},
            )
            .mappings()
            .first()
        )
        if m is None or m["status"] != "pending":
            raise BankRefused("That bank account is not waiting to be confirmed.")
        right = (
            a is not None
            and b is not None
            and hmac.compare_digest(_hash(token, a, b), m["check_hash"])
        )
        tries = m["attempts"] + 1
        status = "verified" if right else ("failed" if tries >= ATTEMPTS else "pending")
        conn.execute(
            text(
                "UPDATE payments.bank_method SET attempts = :n, status = :s, decided_at = "
                "CASE WHEN :s = 'pending' THEN NULL ELSE clock_timestamp() END WHERE token = :t"
            ),
            {"n": tries, "s": status, "t": token},
        )
        event(
            conn,
            property_id=m["property_id"],
            party_id=party_id,
            subject="bank",
            ref=token,
            kind=status if status != "pending" else "wrong_amounts",
            detail=f"Attempt {tries} of {ATTEMPTS}",
        )
    if status == "failed":
        # Never usable now; its sealed number is retired so the household can add it again.
        vault_bank.remove(engine, token, "Could not be confirmed after three tries")
    return status


def bank_accounts(conn: Connection, party_id: uuid.UUID, include_removed=False) -> list[dict]:
    """The household's bank accounts, newest first, with what may be shown of each."""
    rows = conn.execute(
        text(
            "SELECT m.token, m.status, m.attempts, m.sent_on, m.created_at, f.routing, "
            "f.last4, f.account_type, f.holder_name FROM payments.bank_method m "
            "CROSS JOIN LATERAL vault.bank_facts(m.token) f WHERE m.party_id = :p "
            + ("" if include_removed else "AND m.status <> 'removed' ")
            + "ORDER BY m.created_at DESC"
        ),
        {"p": party_id},
    ).mappings()
    out = []
    for r in rows:
        d = dict(r)
        d["words"] = f"{d['account_type'].title()} ending {d['last4']}"
        d["status_words"] = STATUS_WORDS[d["status"]]
        d["tries_left"] = ATTEMPTS - d["attempts"]
        out.append(d)
    return out


def verified_bank(conn: Connection, token: str, party_id: uuid.UUID | None = None) -> dict | None:
    """The account if it is on file, validated and (when a household is named) theirs."""
    row = (
        conn.execute(
            text(
                "SELECT m.*, f.routing, f.last4, f.account_type, f.holder_name, f.removed "
                "FROM payments.bank_method m CROSS JOIN LATERAL vault.bank_facts(m.token) f "
                "WHERE m.token = :t"
            ),
            {"t": token},
        )
        .mappings()
        .first()
    )
    if row is None or row["status"] != "verified" or row["removed"]:
        return None
    if party_id is not None and row["party_id"] != party_id:
        return None
    return dict(row)


def remove_bank_account(
    engine: Engine, token: str, party_id: uuid.UUID | None, why: str
) -> dict | None:
    """Take the account off file. The sealed number stays behind the payments already made but
    can never be opened again. Returns the account's row, or None if there was nothing to do.
    The caller ends any autopay drawing on it (upp.payments.autopay.end_for_method)."""
    with engine.begin() as conn:
        m = (
            conn.execute(
                text("SELECT * FROM payments.bank_method WHERE token = :t FOR UPDATE"),
                {"t": token},
            )
            .mappings()
            .first()
        )
        if m is None or m["status"] == "removed":
            return None
        if party_id is not None and m["party_id"] != party_id:
            return None
        conn.execute(
            text(
                "UPDATE payments.bank_method SET status = 'removed', "
                "decided_at = coalesce(decided_at, clock_timestamp()) WHERE token = :t"
            ),
            {"t": token},
        )
        event(
            conn,
            property_id=m["property_id"],
            party_id=m["party_id"],
            subject="bank",
            ref=token,
            kind="removed",
            detail=why,
        )
    vault_bank.remove(engine, token, why)
    return dict(m)
