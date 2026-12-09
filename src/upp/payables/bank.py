"""Vendor bank accounts in the vault (decision 0050).

The account number is sealed with AES-256-GCM under the vault's own key ring, bound to its
token, exactly as card numbers are (decision 0034). Only the role upp_vault reads it, and
every opening is logged with its purpose. The routing number is public and held in the clear
so it can be checked and shown. The rest of the platform sees the routing number, the last
four digits, the account type and the name on the account.
"""

from __future__ import annotations

import secrets
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from upp.crypto import open_sealed, seal
from upp.payables.nacha import routing_ok
from upp.payments.vault import fingerprint, vault_ring


class BankRefused(ValueError):
    """The bank account cannot be accepted; the message says why."""


def check(routing: str, account: str) -> tuple[str, str]:
    routing = "".join(ch for ch in routing if ch.isdigit())
    account = "".join(ch for ch in account if ch not in " -")
    if not routing_ok(routing):
        raise BankRefused("That routing number is not right. It is nine digits.")
    if not account.isdigit() or not 4 <= len(account) <= 17:
        raise BankRefused("That account number is not right. It is 4 to 17 digits.")
    return routing, account


def _as_vault(conn: Connection) -> None:
    conn.execute(text("SET LOCAL ROLE upp_vault"))


def _log(conn: Connection, token: str, action: str, purpose: str) -> None:
    conn.execute(
        text("INSERT INTO vault.bank_access_event (token, action, purpose) VALUES (:t, :a, :p)"),
        {"t": token, "a": action, "p": purpose},
    )


def tokenize(
    engine: Engine,
    *,
    party_id: uuid.UUID,
    routing: str,
    account: str,
    account_type: str,
    holder_name: str,
    purpose: str = "vendor bank account entered",
) -> str:
    routing, account = check(routing, account)
    if account_type not in ("checking", "savings"):
        raise BankRefused("An account is checking or savings.")
    holder = (holder_name or "").strip()
    if not holder:
        raise BankRefused("Please give the name on the account.")
    token = "tok_b_" + secrets.token_urlsafe(18)
    sealed = seal(account.encode(), bound_to=token.encode(), ring=vault_ring())
    with engine.begin() as conn:
        _as_vault(conn)
        conn.execute(
            text(
                "INSERT INTO vault.bank_account (token, party_id, routing, sealed_account, "
                "fingerprint, last4, account_type, holder_name) VALUES (:t, :p, :r, :s, :f, "
                ":l, :ty, :h)"
            ),
            {
                "t": token,
                "p": party_id,
                "r": routing,
                "s": sealed,
                "f": fingerprint("bank:" + routing + ":" + account),
                "l": account[-4:],
                "ty": account_type,
                "h": holder,
            },
        )
        _log(conn, token, "sealed", purpose)
    return token


def open_account(engine: Engine, token: str, purpose: str) -> str:
    """The account number, for the bank file only. Logged every time."""
    with engine.begin() as conn:
        _as_vault(conn)
        row = conn.execute(
            text("SELECT sealed_account, removed_at FROM vault.bank_account WHERE token = :t"),
            {"t": token},
        ).first()
        if row is None or row.removed_at is not None:
            raise BankRefused("That bank account is no longer on file.")
        _log(conn, token, "opened", purpose)
    return open_sealed(
        bytes(row.sealed_account), bound_to=token.encode(), ring=vault_ring()
    ).decode()


def remove(engine: Engine, token: str, purpose: str) -> None:
    with engine.begin() as conn:
        _as_vault(conn)
        done = conn.execute(
            text(
                "UPDATE vault.bank_account SET removed_at = clock_timestamp() WHERE token = :t "
                "AND removed_at IS NULL"
            ),
            {"t": token},
        ).rowcount
        if done:
            _log(conn, token, "removed", purpose)


def facts(conn: Connection, token: str) -> dict | None:
    row = conn.execute(text("SELECT * FROM vault.bank_facts(:t)"), {"t": token}).mappings().first()
    return dict(row) if row else None
