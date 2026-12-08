"""Eviction status: the legal matter on a lease and the steps it takes (decision 0025).

The words follow Michigan summary proceedings (a demand for possession or notice to quit,
then a complaint in district court, a hearing, a judgment, and an order of eviction the
landlord applies for once the judgment's deadline has passed). The platform records what
happened and when; it gives no legal advice and never decides a step on its own.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

REASONS = (
    ("nonpayment", "Nonpayment of rent"),
    ("end_of_tenancy", "End of tenancy"),
    ("health_hazard_or_damage", "Health hazard or damage"),
    ("lease_violation", "Lease violation"),
    ("other", "Other"),
)
STAGES = (
    ("notice_served", "Notice served"),
    ("complaint_filed", "Complaint filed"),
    ("hearing_set", "Hearing set"),
    ("judgment", "Judgment entered"),
    ("order_requested", "Order of eviction requested"),
    ("order_issued", "Order of eviction issued"),
    ("possession_returned", "Possession returned"),
)
OUTCOMES = (
    ("paid_and_dismissed", "Paid and dismissed"),
    ("payment_plan", "Payment plan agreed"),
    ("dismissed", "Dismissed"),
    ("resident_moved_out", "Resident moved out"),
    ("possession_returned", "Possession returned"),
    ("withdrawn", "Withdrawn"),
)
STAGE_WORDS = dict(STAGES)
REASON_WORDS = dict(REASONS)
OUTCOME_WORDS = dict(OUTCOMES)


class LegalRefused(Exception):
    """The step cannot be recorded as asked. The argument is the console's message key."""


def status(s: Session, agreement_id: uuid.UUID) -> dict | None:
    """The open matter on a lease with its current step, or None."""
    row = (
        s.execute(
            text(
                "SELECT * FROM agreement.legal_status WHERE agreement_id = :a AND closed_at IS NULL"
            ),
            {"a": agreement_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def open_statuses(s: Session, agreement_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    if not agreement_ids:
        return {}
    rows = s.execute(
        text(
            "SELECT * FROM agreement.legal_status WHERE closed_at IS NULL "
            "AND agreement_id = ANY(:ids)"
        ),
        {"ids": list(agreement_ids)},
    ).mappings()
    return {r["agreement_id"]: dict(r) for r in rows}


def history(s: Session, agreement_id: uuid.UUID) -> list[dict]:
    """Every matter on the lease, newest first, each with its steps oldest first."""
    matters = [
        dict(r)
        for r in s.execute(
            text(
                "SELECT * FROM agreement.legal_status WHERE agreement_id = :a "
                "ORDER BY opened_at DESC"
            ),
            {"a": agreement_id},
        ).mappings()
    ]
    for m in matters:
        m["steps"] = [
            dict(r)
            for r in s.execute(
                text(
                    "SELECT stage::text AS stage, on_date, note, recorded_at, recorded_by "
                    "FROM agreement.legal_step WHERE matter_id = :m "
                    "ORDER BY on_date, recorded_at, id"
                ),
                {"m": m["matter_id"]},
            ).mappings()
        ]
    return matters


def open_matter(
    s: Session,
    agreement_id: uuid.UUID,
    *,
    reason: str,
    served_on: date,
    note: str | None = None,
    today: date,
) -> uuid.UUID:
    """Open a matter with its first step, the notice served."""
    if reason not in REASON_WORDS:
        raise LegalRefused("legal_incomplete")
    if served_on > today:
        raise LegalRefused("legal_future")
    if status(s, agreement_id):
        raise LegalRefused("legal_exists")
    matter = s.execute(
        text(
            "INSERT INTO agreement.legal_matter (agreement_id, reason) "
            "VALUES (:a, CAST(:r AS agreement.legal_reason)) RETURNING id"
        ),
        {"a": agreement_id, "r": reason},
    ).scalar_one()
    _step(s, matter, "notice_served", served_on, note)
    return matter


def record_step(
    s: Session,
    agreement_id: uuid.UUID,
    *,
    stage: str,
    on_date: date,
    note: str | None = None,
    case_number: str | None = None,
    court: str | None = None,
    today: date,
) -> None:
    """Record the next step. A hearing may be set for a future day; nothing else may."""
    current = status(s, agreement_id)
    if not current:
        raise LegalRefused("legal_none")
    if stage not in STAGE_WORDS:
        raise LegalRefused("legal_incomplete")
    if on_date > today and stage != "hearing_set":
        raise LegalRefused("legal_future")
    if current["on_date"] and on_date < current["on_date"] and stage != "hearing_set":
        raise LegalRefused("legal_order")
    case_number = (case_number or "").strip() or None
    court = (court or "").strip() or None
    if case_number or court:
        s.execute(
            text(
                "UPDATE agreement.legal_matter SET case_number = coalesce(case_number, :c), "
                "court = coalesce(court, :ct) WHERE id = :m"
            ),
            {"c": case_number, "ct": court, "m": current["matter_id"]},
        )
    _step(s, current["matter_id"], stage, on_date, note)


def close_matter(s: Session, agreement_id: uuid.UUID, *, outcome: str) -> None:
    current = status(s, agreement_id)
    if not current:
        raise LegalRefused("legal_none")
    if outcome not in OUTCOME_WORDS:
        raise LegalRefused("legal_incomplete")
    s.execute(
        text(
            "UPDATE agreement.legal_matter SET closed_at = clock_timestamp(), "
            "outcome = CAST(:o AS agreement.legal_outcome) WHERE id = :m"
        ),
        {"o": outcome, "m": current["matter_id"]},
    )


def _step(s: Session, matter: uuid.UUID, stage: str, on_date: date, note: str | None) -> None:
    s.execute(
        text(
            "INSERT INTO agreement.legal_step (matter_id, stage, on_date, note) "
            "VALUES (:m, CAST(:st AS agreement.legal_stage), :d, :n)"
        ),
        {"m": matter, "st": stage, "d": on_date, "n": (note or "").strip() or None},
    )
