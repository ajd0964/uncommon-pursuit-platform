"""Promise to Pay (decision 0026): what a household commits to pay, by when, and whether
the ledger shows it kept. Statuses are read, never stored:

- kept: payments recorded on the lease after the promise, received on or before the day
  promised, reach the amount;
- withdrawn: taken back by the team, with the reason;
- replaced: a newer promise on the lease was recorded while this one was still open;
- broken: the day promised has passed without the amount;
- open: the day promised is today or ahead (due today on the day itself).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.receivables.methods import METHODS

CHANNELS = (
    ("phone", "Phone call"),
    ("in_person", "In person"),
    ("text", "Text message"),
    ("email", "Email"),
    ("portal", "Resident portal"),
    ("letter", "Letter"),
)
CHANNEL_WORDS = dict(CHANNELS)
STATUS_WORDS = {
    "open": "Promised",
    "due": "Due today",
    "kept": "Kept",
    "broken": "Broken",
    "replaced": "Replaced",
    "withdrawn": "Withdrawn",
}
LONGEST = 45  # days ahead a promise may run (decision 0026, held for veto)


class PromiseRefused(Exception):
    """The promise cannot be recorded as asked. The argument is the console's message key."""


def status_of(p: dict, today: date) -> str:
    if p["withdrawn_at"] is not None:
        return "withdrawn"
    if p["paid_toward"] >= p["amount"]:
        return "kept"
    if p["replaced"]:
        return "replaced"
    if p["promised_on"] < today:
        return "broken"
    return "due" if p["promised_on"] == today else "open"


def promises(s: Session, agreement_ids: list[uuid.UUID], today: date) -> list[dict]:
    """Every promise on the leases, newest first, each with its status."""
    if not agreement_ids:
        return []
    rows = [
        dict(r)
        for r in s.execute(
            text(
                "SELECT * FROM agreement.promise_progress WHERE agreement_id = ANY(:ids) "
                "ORDER BY recorded_at DESC, id DESC"
            ),
            {"ids": list(agreement_ids)},
        ).mappings()
    ]
    for r in rows:
        r["status"] = status_of(r, today)
        r["short"] = max(r["amount"] - r["paid_toward"], Decimal(0))
    return rows


def current(rows: list[dict]) -> dict[uuid.UUID, dict]:
    """The promise that speaks for each lease: the newest one not withdrawn or replaced."""
    found: dict[uuid.UUID, dict] = {}
    for r in rows:  # newest first
        if r["status"] in ("withdrawn", "replaced"):
            continue
        found.setdefault(r["agreement_id"], r)
    return found


def record(
    s: Session,
    agreement_id: uuid.UUID,
    *,
    amount: Decimal | None,
    promised_on: date | None,
    channel: str,
    their_words: str | None,
    by_party: uuid.UUID | None,
    today: date,
    pay_by: str | None = None,
) -> uuid.UUID:
    if amount is None or amount <= 0 or promised_on is None or channel not in CHANNEL_WORDS:
        raise PromiseRefused("promise_incomplete")
    pay_by = pay_by or None
    if pay_by is not None and pay_by not in dict(METHODS):
        raise PromiseRefused("promise_incomplete")
    if promised_on < today or promised_on > today + timedelta(days=LONGEST):
        raise PromiseRefused("promise_window")
    return s.execute(
        text(
            "INSERT INTO agreement.promise_to_pay (agreement_id, amount, made_on, promised_on, "
            "channel, their_words, by_party, pay_by) VALUES (:a, :amt, :made, :on, :c, :w, :p, :m) "
            "RETURNING id"
        ),
        {
            "a": agreement_id,
            "amt": amount,
            "made": today,
            "on": promised_on,
            "c": channel,
            "w": (their_words or "").strip() or None,
            "p": by_party,
            "m": pay_by,
        },
    ).scalar_one()


def withdraw(s: Session, promise_id: uuid.UUID, agreement_id: uuid.UUID, why: str) -> None:
    why = (why or "").strip()
    if len(why) < 3:
        raise PromiseRefused("promise_withdraw_why")
    done = s.execute(
        text(
            "UPDATE agreement.promise_to_pay SET withdrawn_at = clock_timestamp(), "
            "withdrawn_why = :w WHERE id = :p AND agreement_id = :a AND withdrawn_at IS NULL "
            "RETURNING id"
        ),
        {"w": why, "p": promise_id, "a": agreement_id},
    ).scalar()
    if done is None:
        raise PromiseRefused("promise_withdraw_why")
