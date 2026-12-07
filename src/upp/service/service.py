"""Service: issues and their clocks, work orders, the Recovery Sequence, gestures under the
Authority Principle, inspections, incidents and the Daily Lineup (F06.01 to F06.04,
F06.07, F06.11, F06.12; D02 v157 §02, §06, §18, §22).

The database computes every clock from the canon standard in force, keeps the Recovery
Sequence in order, writes an over-guideline gesture to the daily log and refuses keys before
the punch list is complete. These functions set the audit context and keep each act one
call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.governance import standard_at


def _one(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def _row(session: Session, sql: str, **params):
    return session.execute(text(sql), params).mappings().one()


# Issues -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Issue:
    id: uuid.UUID
    standard_code: str | None
    response_due: datetime | None
    resolution_due: datetime | None
    resolution_share: Decimal | None


def report_issue(
    session: Session,
    *,
    property_id: uuid.UUID,
    category: str,
    channel: str,
    summary: str,
    their_words: str | None = None,
    party_id: uuid.UUID | None = None,
    space_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    reported_at: datetime | None = None,
    actor: str | None = None,
) -> Issue:
    """Record a need from any channel; the clocks come from the standard in force."""
    set_context(session, actor=actor)
    row = _row(
        session,
        "INSERT INTO service.service_issue (property_id, category, channel, summary, "
        "their_words, party_id, space_id, agreement_id, reported_at) VALUES (:p, :c, :ch, :s, "
        ":w, :party, :space, :a, coalesce(:at, clock_timestamp())) "
        "RETURNING id, standard_code, response_due, resolution_due, resolution_share",
        p=property_id,
        c=category,
        ch=channel,
        s=summary,
        w=their_words,
        party=party_id,
        space=space_id,
        a=agreement_id,
        at=reported_at,
    )
    return Issue(**row)


def _event(session, issue_id, kind, note, by_party, at):
    session.execute(
        text(
            "INSERT INTO service.issue_event (issue_id, kind, note, by_party, at) "
            "VALUES (:i, :k, :n, :b, coalesce(:at, clock_timestamp()))"
        ),
        {"i": issue_id, "k": kind, "n": note, "b": by_party, "at": at},
    )


def respond(
    session: Session,
    issue_id: uuid.UUID,
    *,
    note: str,
    by_party: uuid.UUID | None = None,
    at: datetime | None = None,
) -> bool:
    """Record the first response. Returns True when it met the response clock."""
    _event(session, issue_id, "responded", note, by_party, at)
    return _one(
        session,
        "UPDATE service.service_issue SET status = 'responded', "
        "responded_at = coalesce(:at, clock_timestamp()) WHERE id = :i "
        "RETURNING response_due IS NULL OR responded_at <= response_due",
        i=issue_id,
        at=at,
    )


def assign(session: Session, issue_id: uuid.UUID, to: uuid.UUID) -> None:
    session.execute(
        text("UPDATE service.service_issue SET assigned_to = :t WHERE id = :i"),
        {"i": issue_id, "t": to},
    )
    _event(session, issue_id, "assigned", None, to, None)


def resolve(
    session: Session,
    issue_id: uuid.UUID,
    *,
    note: str,
    by_party: uuid.UUID | None = None,
    at: datetime | None = None,
) -> bool:
    """Record the resolution. Returns True when it met the resolution clock."""
    _event(session, issue_id, "resolved", note, by_party, at)
    return _one(
        session,
        "UPDATE service.service_issue SET status = 'resolved', "
        "responded_at = coalesce(responded_at, coalesce(:at, clock_timestamp())), "
        "resolved_at = coalesce(:at, clock_timestamp()) WHERE id = :i "
        "RETURNING resolution_due IS NULL OR resolved_at <= resolution_due",
        i=issue_id,
        at=at,
    )


# Work orders --------------------------------------------------------------------------------


def schedule_work_order(
    session: Session,
    issue_id: uuid.UUID,
    *,
    assignee: uuid.UUID,
    assignee_kind: str,
    resident_summary: str,
    scheduled: tuple[datetime, datetime] | None = None,
    vendor_access: tuple[datetime, datetime] | None = None,
    internal_notes: str | None = None,
) -> uuid.UUID:
    """Schedule the work. A vendor's access is bounded to the window given (D24 §09)."""
    return _one(
        session,
        "INSERT INTO service.work_order (issue_id, assignee, assignee_kind, resident_summary, "
        "scheduled, vendor_access, internal_notes) VALUES (:i, :a, :k, :s, "
        "CASE WHEN CAST(:s0 AS timestamptz) IS NULL THEN NULL "
        "ELSE tstzrange(:s0, :s1, '[)') END, "
        "CASE WHEN CAST(:v0 AS timestamptz) IS NULL THEN NULL "
        "ELSE tstzrange(:v0, :v1, '[)') END, :n) RETURNING id",
        i=issue_id,
        a=assignee,
        k=assignee_kind,
        s=resident_summary,
        s0=scheduled[0] if scheduled else None,
        s1=scheduled[1] if scheduled else None,
        v0=vendor_access[0] if vendor_access else None,
        v1=vendor_access[1] if vendor_access else None,
        n=internal_notes,
    )


def complete_work_order(
    session: Session, work_order_id: uuid.UUID, at: datetime | None = None
) -> None:
    session.execute(
        text(
            "UPDATE service.work_order SET completed_at = coalesce(:at, clock_timestamp()) "
            "WHERE id = :w"
        ),
        {"w": work_order_id, "at": at},
    )


# Gestures and the Authority Principle -------------------------------------------------------


@dataclass(frozen=True)
class Gesture:
    id: uuid.UUID
    guideline: Decimal
    over_guideline: bool
    log_entry_id: uuid.UUID | None


def give_gesture(
    session: Session,
    *,
    property_id: uuid.UUID,
    by_party: uuid.UUID,
    authority_code: str,
    description: str,
    amount: Decimal,
    judgment: str | None = None,
    for_party: uuid.UUID | None = None,
    issue_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> Gesture:
    """Leave something behind. Never refused for its size: over the role's guideline it
    must carry its judgment, which the database writes to the daily log (D02 §06)."""
    row = _row(
        session,
        "INSERT INTO service.gesture (property_id, by_party, authority_code, description, "
        "amount, judgment, for_party, issue_id, given_at) VALUES (:p, :b, :c, :d, :a, :j, :f, "
        ":i, coalesce(:at, clock_timestamp())) "
        "RETURNING id, guideline, over_guideline, log_entry_id",
        p=property_id,
        b=by_party,
        c=authority_code,
        d=description,
        a=amount,
        j=judgment,
        f=for_party,
        i=issue_id,
        at=at,
    )
    return Gesture(**row)


# The Recovery Sequence (D02 v157 §06) -------------------------------------------------------


def open_recovery(session: Session, issue_id: uuid.UUID, at: datetime | None = None) -> uuid.UUID:
    return _one(
        session,
        "INSERT INTO service.recovery_case (issue_id, opened_at) "
        "VALUES (:i, coalesce(:at, clock_timestamp())) RETURNING id",
        i=issue_id,
        at=at,
    )


def _step(session: Session, case_id: uuid.UUID, sets: str, **params) -> None:
    session.execute(
        text(f"UPDATE service.recovery_case SET {sets} WHERE id = :id"), {"id": case_id, **params}
    )


def acknowledge(session: Session, case_id: uuid.UUID, at: datetime | None = None) -> None:
    """Step 1: acknowledge without defense."""
    _step(session, case_id, "acknowledged_at = coalesce(:at, clock_timestamp())", at=at)


def apologize(
    session: Session, case_id: uuid.UUID, specifics: str, at: datetime | None = None
) -> None:
    """Step 2: apologize with specificity: name what went wrong."""
    _step(
        session,
        case_id,
        "apologized_at = coalesce(:at, clock_timestamp()), apology_specifics = :s",
        s=specifics,
        at=at,
    )


def act(
    session: Session,
    case_id: uuid.UUID,
    *,
    owner: uuid.UUID,
    by: datetime,
    at: datetime | None = None,
) -> None:
    """Step 3: act immediately: the person who owns it and when it will be done."""
    _step(
        session,
        case_id,
        "acted_at = coalesce(:at, clock_timestamp()), owner_party = :o, committed_by = :b",
        o=owner,
        b=by,
        at=at,
    )


def leave_something_behind(session: Session, case_id: uuid.UUID, gesture: Gesture) -> None:
    """Step 4: the gesture, given through give_gesture so the guideline applies."""
    _step(session, case_id, "gesture_id = :g", g=gesture.id)


def confirm_satisfaction(
    session: Session, case_id: uuid.UUID, their_words: str, at: datetime | None = None
) -> None:
    """Step 5: follow through; complete only when the person confirms, in their words."""
    _step(
        session,
        case_id,
        "satisfaction_confirmed_at = coalesce(:at, clock_timestamp()), their_confirmation = :w",
        w=their_words,
        at=at,
    )


# Inspections --------------------------------------------------------------------------------


def plan_punch_list(
    session: Session,
    agreement_id: uuid.UUID,
    *,
    move_in_on: date,
    items_total: int,
) -> tuple[uuid.UUID, datetime]:
    """Plan the move-in punch list, due 48 hours before the start of move-in day in the
    property's time zone (D02 §06). Returns the inspection and when it is due."""
    a = _row(
        session,
        "SELECT a.property_id, p.time_zone, (SELECT s.space_id FROM agreement.agreement_space "
        "s WHERE s.agreement_id = a.id ORDER BY s.space_id LIMIT 1) AS space_id "
        "FROM agreement.agreement a JOIN inventory.property_profile p "
        "ON p.entity_id = a.property_id WHERE a.id = :a",
        a=agreement_id,
    )
    tz = ZoneInfo(a["time_zone"])
    std = standard_at(session, "service.move_in_punch_list", move_in_on)
    due = datetime.combine(move_in_on, time(0), tz) - std.response_target
    inspection = _one(
        session,
        "INSERT INTO service.inspection (property_id, space_id, agreement_id, kind, due_by, "
        "items_total) VALUES (:p, :s, :a, 'move_in_punch_list', :d, :n) RETURNING id",
        p=a["property_id"],
        s=a["space_id"],
        a=agreement_id,
        d=due,
        n=items_total,
    )
    return inspection, due


def complete_inspection(
    session: Session,
    inspection_id: uuid.UUID,
    *,
    items_complete: int,
    by_party: uuid.UUID | None = None,
    report_document: uuid.UUID | None = None,
) -> bool:
    """Record the inspection. Returns True when every item is complete."""
    return _one(
        session,
        "UPDATE service.inspection SET completed_at = clock_timestamp(), items_complete = :c, "
        "by_party = :b, report_document = coalesce(:d, report_document) WHERE id = :i "
        "RETURNING items_total > 0 AND items_complete = items_total",
        i=inspection_id,
        c=items_complete,
        b=by_party,
        d=report_document,
    )


# Incidents ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Incident:
    id: uuid.UUID
    standard_code: str
    report_due: datetime


def report_incident(
    session: Session,
    *,
    property_id: uuid.UUID,
    kind: str,
    summary: str,
    occurred_at: datetime | None = None,
    discovered_at: datetime | None = None,
    issue_id: uuid.UUID | None = None,
    actor: str | None = None,
) -> Incident:
    """Record an incident; its report clock runs from discovery (D02 §18, §22; D24 §08)."""
    set_context(session, actor=actor)
    row = _row(
        session,
        "INSERT INTO service.incident (property_id, kind, summary, occurred_at, discovered_at, "
        "issue_id) VALUES (:p, :k, :s, :o, coalesce(:d, clock_timestamp()), :i) "
        "RETURNING id, standard_code, report_due",
        p=property_id,
        k=kind,
        s=summary,
        o=occurred_at,
        d=discovered_at,
        i=issue_id,
    )
    return Incident(**row)


# The Daily Lineup (D02 v157 §02) ------------------------------------------------------------


def next_standard_of_the_day(session: Session, property_id: uuid.UUID) -> int:
    """S1 to S7 in rotation, continuing from the property's last Lineup."""
    last = session.execute(
        text(
            "SELECT standard_of_the_day FROM service.daily_lineup WHERE property_id = :p "
            "ORDER BY shift_date DESC, held_at DESC LIMIT 1"
        ),
        {"p": property_id},
    ).scalar()
    return 1 if last is None else last % 7 + 1


def hold_lineup(
    session: Session,
    *,
    property_id: uuid.UUID,
    shift_date: date,
    led_by: uuid.UUID,
    recognition_round: str,
    story: str,
    anticipation_check: str,
    operational_notes: str = "",
    standard_of_the_day: int | None = None,
    senior_designee: uuid.UUID | None = None,
    single_staffed: bool = False,
    shift: str = "day",
    minutes: int | None = None,
) -> uuid.UUID:
    """Record the five-element Lineup; a senior designee is written to the daily log."""
    number = standard_of_the_day or next_standard_of_the_day(session, property_id)
    return _one(
        session,
        "INSERT INTO service.daily_lineup (property_id, shift_date, shift, led_by, "
        "single_staffed, senior_designee, recognition_round, standard_of_the_day, story, "
        "anticipation_check, operational_notes, minutes) VALUES (:p, :d, :sh, :l, :ss, :sd, "
        ":r, :n, :st, :ac, :on, :m) RETURNING id",
        p=property_id,
        d=shift_date,
        sh=shift,
        l=led_by,
        ss=single_staffed,
        sd=senior_designee,
        r=recognition_round,
        n=number,
        st=story,
        ac=anticipation_check,
        on=operational_notes,
        m=minutes,
    )


@dataclass(frozen=True)
class LineupBrief:
    standard_number: int
    standard_name: str
    recoveries_to_review: list[uuid.UUID]
    late_issues: list[uuid.UUID]
    overages_since_last: list[str]


def lineup_brief(session: Session, property_id: uuid.UUID, shift_date: date) -> LineupBrief:
    """What the Lineup leader brings: the Standard of the Day, every confirmed recovery not
    yet reviewed, open issues past a clock, and authority overages since yesterday."""
    number = next_standard_of_the_day(session, property_id)
    name = _one(session, "SELECT name FROM service.seven_standards WHERE number = :n", n=number)
    recoveries = (
        session.execute(
            text(
                "SELECT r.id FROM service.recovery_case r JOIN service.service_issue i "
                "ON i.id = r.issue_id WHERE i.property_id = :p "
                "AND r.satisfaction_confirmed_at IS NOT NULL AND r.lineup_reviewed_on IS NULL "
                "ORDER BY r.satisfaction_confirmed_at"
            ),
            {"p": property_id},
        )
        .scalars()
        .all()
    )
    late = (
        session.execute(
            text(
                "SELECT id FROM service.issue_clock WHERE property_id = :p "
                "AND status IN ('open', 'responded') AND (response_late OR resolution_late) "
                "ORDER BY reported_at"
            ),
            {"p": property_id},
        )
        .scalars()
        .all()
    )
    overages = (
        session.execute(
            text(
                "SELECT body FROM service.daily_log_entry WHERE property_id = :p "
                "AND kind = 'authority_overage' AND shift_date >= :d - 1 AND shift_date < :d "
                "ORDER BY recorded_at"
            ),
            {"p": property_id, "d": shift_date},
        )
        .scalars()
        .all()
    )
    return LineupBrief(number, name, list(recoveries), list(late), list(overages))


def mark_recoveries_reviewed(session: Session, case_ids: list[uuid.UUID], on: date) -> None:
    session.execute(
        text("UPDATE service.recovery_case SET lineup_reviewed_on = :d WHERE id = ANY(:ids)"),
        {"d": on, "ids": case_ids},
    )


__all__ = [
    "Gesture",
    "Incident",
    "Issue",
    "LineupBrief",
    "acknowledge",
    "act",
    "apologize",
    "assign",
    "complete_inspection",
    "complete_work_order",
    "confirm_satisfaction",
    "give_gesture",
    "hold_lineup",
    "leave_something_behind",
    "lineup_brief",
    "mark_recoveries_reviewed",
    "next_standard_of_the_day",
    "open_recovery",
    "plan_punch_list",
    "report_incident",
    "report_issue",
    "resolve",
    "respond",
    "schedule_work_order",
]
