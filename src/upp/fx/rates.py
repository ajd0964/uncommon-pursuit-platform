"""Exchange rates (decision 0062).

A rate says how many units of the quote currency one unit of the base currency buys. Rates
are append-only; for one day and kind the latest recorded stands, so a correction is a new
row. A lookup takes the latest rate on or before the date, uses the inverse of the opposite
pair when only that is held, and refuses a rate older than MAX_AGE_DAYS so a stale rate is
never used without anyone knowing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import text

KINDS = ("spot", "average", "closing", "historical")
MAX_AGE_DAYS = 7


class RateMissing(LookupError):
    pass


@dataclass(frozen=True)
class Rate:
    id: uuid.UUID | None
    base: str
    quote: str
    kind: str
    as_of: date
    rate: Decimal
    inverted: bool = False


def record(
    conn,
    base: str,
    quote: str,
    kind: str,
    as_of: date,
    rate,
    source: str,
    source_ref: str | None = None,
) -> uuid.UUID:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    return conn.execute(
        text(
            "INSERT INTO fx.rate (base, quote, kind, as_of, rate, source, source_ref) "
            "VALUES (:b, :q, :k, :d, :r, :s, :ref) RETURNING id"
        ),
        {
            "b": base,
            "q": quote,
            "k": kind,
            "d": as_of,
            "r": Decimal(rate),
            "s": source,
            "ref": source_ref,
        },
    ).scalar_one()


_LATEST = """
SELECT id, as_of, rate FROM fx.rate
 WHERE base = :b AND quote = :q AND kind = :k AND as_of <= :d
 ORDER BY as_of DESC, recorded_at DESC LIMIT 1
"""


def rate_for(
    conn,
    base: str,
    quote: str,
    on: date,
    kind: str = "spot",
    *,
    max_age_days: int | None = MAX_AGE_DAYS,
) -> Rate:
    """The rate to convert `base` into `quote` on `on`."""
    if base == quote:
        return Rate(None, base, quote, kind, on, Decimal(1))
    direct = conn.execute(text(_LATEST), {"b": base, "q": quote, "k": kind, "d": on}).first()
    inverse = conn.execute(text(_LATEST), {"b": quote, "q": base, "k": kind, "d": on}).first()
    pick, inverted = direct, False
    if direct is None or (inverse is not None and inverse.as_of > direct.as_of):
        pick, inverted = inverse, inverse is not None
    if pick is None:
        raise RateMissing(f"no {kind} rate from {base} to {quote} on or before {on}")
    if max_age_days is not None and (on - pick.as_of).days > max_age_days:
        raise RateMissing(
            f"the latest {kind} rate from {base} to {quote} is from {pick.as_of}, more than "
            f"{max_age_days} days before {on}; record a current rate"
        )
    value = Decimal(1) / Decimal(pick.rate) if inverted else Decimal(pick.rate)
    return Rate(pick.id, base, quote, kind, pick.as_of, value, inverted)


def recent(conn, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        text(
            "SELECT id, base, quote, kind, as_of, rate, source, source_ref, recorded_at, "
            "recorded_by FROM fx.rate ORDER BY as_of DESC, recorded_at DESC LIMIT :n"
        ),
        {"n": limit},
    ).mappings()
    return [dict(r) for r in rows]
