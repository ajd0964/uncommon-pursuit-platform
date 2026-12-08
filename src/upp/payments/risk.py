"""Risk rules, checked before a card is sent for authorization (decision 0034).

The rules are data (payments.risk_rule), so the office can tune a threshold without a
release. A payment a rule holds is recorded as declined with the rule's reason and is never
sent to the processor. The dispute ratio is watched, not enforced: it is shown to the office
against its threshold.

Rulings held for the owner's veto: the starting thresholds (5 attempts, 3 declines and 3
different cards per household in 24 hours; $5,000 largest payment unless the community's
onboarding sets its own; dispute ratio watched at 1% over 30 days).
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import text


def rules(conn) -> dict[str, dict]:
    return {
        r["code"]: dict(r)
        for r in conn.execute(text("SELECT * FROM payments.risk_rule ORDER BY code")).mappings()
    }


def _count(conn, sql: str, **params) -> int:
    return int(conn.execute(text(sql), params).scalar() or 0)


def hold_reason(
    conn,
    *,
    agreement_id: uuid.UUID,
    property_id: uuid.UUID,
    amount: Decimal,
    card_fingerprint: str | None,
    exclude_intent: uuid.UUID | None = None,
) -> str | None:
    """Why this payment is held, or None. Counts the household's earlier attempts only."""
    r = {k: v for k, v in rules(conn).items() if v["active"]}
    other = "AND id <> :x" if exclude_intent else ""
    base = {"a": agreement_id, "x": exclude_intent}

    def window(code: str) -> str:
        hours = int(r[code]["window_hours"])
        return f"created_at > clock_timestamp() - make_interval(hours => {hours})"

    if "largest_payment" in r:
        limit = (
            conn.execute(
                text("SELECT largest_payment FROM payments.merchant WHERE property_id = :p"),
                {"p": property_id},
            ).scalar()
            or r["largest_payment"]["threshold"]
        )
        if amount > limit:
            return f"Held: more than the ${limit:,.2f} largest card payment for this community"
    if "attempts_per_household" in r:
        n = _count(
            conn,
            f"SELECT count(*) FROM payments.intent WHERE agreement_id = :a {other} "
            f"AND {window('attempts_per_household')}",
            **base,
        )
        if n >= r["attempts_per_household"]["threshold"]:
            return "Held: too many card attempts from this household today"
    if "declines_per_household" in r:
        n = _count(
            conn,
            f"SELECT count(*) FROM payments.intent WHERE agreement_id = :a {other} "
            f"AND status = 'declined' AND {window('declines_per_household')}",
            **base,
        )
        if n >= r["declines_per_household"]["threshold"]:
            return "Held: too many declined cards from this household today"
    if "cards_per_household" in r and card_fingerprint:
        seen = {
            f
            for (f,) in conn.execute(
                text(
                    f"SELECT DISTINCT card_fingerprint FROM payments.intent WHERE agreement_id = "
                    f":a {other} AND card_fingerprint IS NOT NULL AND "
                    f"{window('cards_per_household')}"
                ),
                base,
            )
        }
        if card_fingerprint not in seen and len(seen) >= r["cards_per_household"]["threshold"]:
            return "Held: too many different cards from this household today"
    return None


def metrics(conn, property_id: uuid.UUID) -> dict:
    """Disputes and refunds as a share of card sales over the watch window."""
    r = rules(conn).get("dispute_ratio_watch")
    hours = int(r["window_hours"]) if r else 720
    row = (
        conn.execute(
            text(
                "SELECT count(*) FILTER (WHERE status IN ('captured', 'settled', 'refunded', "
                "'charged_back')) AS sales, count(*) FILTER (WHERE status = 'charged_back') AS "
                "chargebacks, count(*) FILTER (WHERE status = 'refunded') AS refunds, "
                "count(*) FILTER (WHERE status = 'declined' AND decline_reason LIKE 'Held:%') "
                "AS held FROM payments.intent WHERE property_id = :p AND created_at > "
                "clock_timestamp() - make_interval(hours => :h)"
            ),
            {"p": property_id, "h": hours},
        )
        .mappings()
        .one()
    )
    sales = row["sales"]
    ratio = Decimal(row["chargebacks"]) / sales if sales else Decimal(0)
    watch = r["threshold"] if r else Decimal("0.01")
    return {
        **dict(row),
        "dispute_ratio": ratio,
        "refund_ratio": Decimal(row["refunds"]) / sales if sales else Decimal(0),
        "watch": watch,
        "over": sales > 0 and ratio >= watch,
        "days": hours // 24,
    }
