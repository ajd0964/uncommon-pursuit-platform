"""Agreements: the lot lease and its lifecycle, from draft to signature, move-in, renewal,
notice and move-out (F04.03, F04.05, F04.11, F04.12).

The database enforces the lifecycle, the signatures and the calendar; these functions set
the audit context and keep each step one call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.governance import standard_at


@dataclass(frozen=True)
class Charge:
    code: str
    description: str
    amount: Decimal
    ledger_account: str
    frequency: str = "monthly"
    due_day: int | None = 1
    tax_treatment: str = "exempt"


def _one(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def _property_tz(session: Session, property_id: uuid.UUID) -> ZoneInfo:
    return ZoneInfo(
        _one(
            session,
            "SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p",
            p=property_id,
        )
    )


def _start_of(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(0), tz)


def create_lot_lease(
    session: Session,
    *,
    property_id: uuid.UUID,
    issuing_entity_id: uuid.UUID,
    reference: str,
    lot_id: uuid.UUID,
    lessees: list[uuid.UUID],
    starts_on: date,
    ends_on: date | None,
    charges: list[Charge],
    occupants: list[uuid.UUID] = (),
    notice_days: int | None = None,
    jurisdiction: str | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    """A draft lot lease holding the lot on the calendar from its first day. `ends_on` is the
    first day after the term (exclusive); None makes it month to month."""
    return create_agreement(
        session,
        agreement_type="lot_lease",
        claim_reason="lot_lease",
        property_id=property_id,
        issuing_entity_id=issuing_entity_id,
        reference=reference,
        space_id=lot_id,
        lessees=lessees,
        starts_on=starts_on,
        ends_on=ends_on,
        charges=charges,
        occupants=occupants,
        notice_days=notice_days,
        jurisdiction=jurisdiction,
        actor=actor,
    )


def create_agreement(
    session: Session,
    *,
    agreement_type: str,
    claim_reason: str,
    property_id: uuid.UUID,
    issuing_entity_id: uuid.UUID,
    reference: str,
    space_id: uuid.UUID,
    lessees: list[uuid.UUID],
    starts_on: date,
    ends_on: date | None,
    charges: list[Charge],
    occupants: list[uuid.UUID] = (),
    notice_days: int | None = None,
    jurisdiction: str | None = None,
    lessee_role: str = "lessee",
    hold_until_end: bool = False,
    actor: str | None = None,
) -> uuid.UUID:
    """A draft occupancy agreement of any kind (a home site, apartment or commercial lease, a
    seasonal stay or a reservation) holding its unit on the calendar from its first day.
    `ends_on` is the first day after the term (exclusive); None makes it month to month. A
    lease holds its unit open-ended until move-out; a stay (`hold_until_end`) holds it only
    for its nights."""
    set_context(session, actor=actor)
    tz = _property_tz(session, property_id)
    if jurisdiction is None:
        jurisdiction = _one(
            session,
            "SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p",
            p=property_id,
        )
    agreement_id = _one(
        session,
        "INSERT INTO agreement.agreement (type, issuing_entity_id, property_id, jurisdiction, "
        "reference) VALUES (CAST(:t AS agreement.agreement_type), :e, :p, :j, :r) RETURNING id",
        t=agreement_type,
        e=issuing_entity_id,
        p=property_id,
        j=jurisdiction,
        r=reference,
    )
    for role, parties in ((lessee_role, lessees), ("occupant", occupants)):
        for party in parties:
            session.execute(
                text(
                    "INSERT INTO agreement.agreement_party (agreement_id, party_id, role, valid) "
                    "VALUES (:a, :p, CAST(:r AS agreement.party_role), daterange(:s, NULL))"
                ),
                {"a": agreement_id, "p": party, "r": role, "s": starts_on},
            )
    session.execute(
        text(
            "INSERT INTO agreement.term_version (agreement_id, version, kind, term, "
            "month_to_month, notice_days) VALUES (:a, 1, 'original', daterange(:s, :e), :m, :n)"
        ),
        {
            "a": agreement_id,
            "s": starts_on,
            "e": ends_on,
            "m": ends_on is None,
            "n": notice_days,
        },
    )
    until = _start_of(ends_on, tz) if (hold_until_end and ends_on) else None
    claim = _one(
        session,
        "INSERT INTO inventory.occupancy_claim (space_id, during, reason, agreement_id) "
        "VALUES (:s, tstzrange(:f, :u, '[)'), CAST(:why AS inventory.claim_reason), :a) "
        "RETURNING id",
        s=space_id,
        f=_start_of(starts_on, tz),
        u=until,
        why=claim_reason,
        a=agreement_id,
    )
    session.execute(
        text(
            "INSERT INTO agreement.agreement_space (agreement_id, space_id, claim_id) "
            "VALUES (:a, :s, :c)"
        ),
        {"a": agreement_id, "s": space_id, "c": claim},
    )
    for c in charges:
        add_charge(session, agreement_id, c, starts_on=starts_on)
    return agreement_id


def add_charge(
    session: Session, agreement_id: uuid.UUID, charge: Charge, *, starts_on: date
) -> uuid.UUID:
    return _one(
        session,
        "INSERT INTO agreement.charge_schedule (agreement_id, code, description, amount, "
        "frequency, due_day, ledger_account, tax_treatment, effective) VALUES (:a, :c, :d, "
        ":amt, :f, :due, :acct, :tax, daterange(:s, NULL)) RETURNING id",
        a=agreement_id,
        c=charge.code,
        d=charge.description,
        amt=charge.amount,
        f=charge.frequency,
        due=charge.due_day if charge.frequency == "monthly" else None,
        acct=charge.ledger_account,
        tax=charge.tax_treatment,
        s=starts_on,
    )


def change_charge(
    session: Session,
    agreement_id: uuid.UUID,
    code: str,
    new_amount: Decimal,
    *,
    from_date: date,
    actor: str | None = None,
    reason: str,
) -> uuid.UUID:
    """A rate change: close the line in force and open a new one from `from_date`."""
    set_context(session, actor=actor, reason=reason)
    old = (
        session.execute(
            text(
                "SELECT * FROM agreement.charge_schedule WHERE agreement_id = :a AND code = :c "
                "AND effective @> :d"
            ),
            {"a": agreement_id, "c": code, "d": from_date},
        )
        .mappings()
        .one()
    )
    session.execute(
        text(
            "UPDATE agreement.charge_schedule SET effective = daterange(lower(effective), :d) "
            "WHERE id = :i"
        ),
        {"d": from_date, "i": old["id"]},
    )
    return add_charge(
        session,
        agreement_id,
        Charge(
            code=code,
            description=old["description"],
            amount=new_amount,
            ledger_account=old["ledger_account"],
            frequency=old["frequency"],
            due_day=old["due_day"],
            tax_treatment=old["tax_treatment"],
        ),
        starts_on=from_date,
    )


def attach_document(session: Session, agreement_id: uuid.UUID, document_id: uuid.UUID) -> None:
    """Attach the filed lease document to the current, unsigned version."""
    session.execute(
        text(
            "UPDATE agreement.term_version SET document_id = :d WHERE id = "
            "(SELECT id FROM agreement.current_version(:a))"
        ),
        {"d": document_id, "a": agreement_id},
    )


def _set_status(session: Session, agreement_id: uuid.UUID, status: str, **extra) -> None:
    sets = ", ".join(["status = :s"] + [f"{k} = :{k}" for k in extra])
    session.execute(
        text(f"UPDATE agreement.agreement SET {sets} WHERE id = :a"),
        {"s": status, "a": agreement_id, **extra},
    )


def send_for_signature(session: Session, agreement_id: uuid.UUID) -> None:
    _set_status(session, agreement_id, "pending_signature")


def sign(
    session: Session,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID,
    *,
    document_sha256: bytes,
    method: str = "electronic",
    electronic_consent: uuid.UUID | None = None,
    evidence: dict | None = None,
    at: datetime | None = None,
) -> uuid.UUID:
    """Record a signature over the current version's filed document."""
    import json

    return _one(
        session,
        "INSERT INTO agreement.signature (term_version_id, party_id, method, signed_at, "
        "electronic_consent, evidence, document_sha256) VALUES ((SELECT id FROM "
        "agreement.current_version(:a)), :p, :m, coalesce(:t, clock_timestamp()), :c, "
        "CAST(:e AS jsonb), :h) RETURNING id",
        a=agreement_id,
        p=party_id,
        m=method,
        t=at,
        c=electronic_consent,
        e=json.dumps(evidence or {}),
        h=document_sha256,
    )


def activate(session: Session, agreement_id: uuid.UUID) -> None:
    """Refused by the database unless every lessee has signed the current version."""
    _set_status(session, agreement_id, "active")


def record_move_in(session: Session, agreement_id: uuid.UUID, on: date) -> uuid.UUID:
    return _one(
        session,
        "INSERT INTO agreement.move_event (agreement_id, kind, occurs_on) "
        "VALUES (:a, 'move_in', :d) RETURNING id",
        a=agreement_id,
        d=on,
    )


def give_notice(
    session: Session,
    agreement_id: uuid.UUID,
    *,
    move_out_on: date,
    departure_type: str,
    given_by: uuid.UUID | None,
    actor: str | None = None,
) -> datetime:
    """Record notice of departure and return when the move-out guide is owed (D05 §04)."""
    set_context(session, actor=actor)
    session.execute(
        text(
            "INSERT INTO agreement.move_event (agreement_id, kind, occurs_on, departure_type, "
            "given_by) VALUES (:a, 'notice', :d, :t, :g)"
        ),
        {"a": agreement_id, "d": move_out_on, "t": departure_type, "g": given_by},
    )
    _set_status(session, agreement_id, "notice_given")
    guide = standard_at(session, "departure.move_out_guide")
    return _one(session, "SELECT clock_timestamp()") + guide.response_target


def record_move_out(
    session: Session,
    agreement_id: uuid.UUID,
    *,
    on: date,
    departure_type: str,
    actor: str | None = None,
) -> None:
    """The resident has left: end the calendar claim at the start of `on` (property time),
    close every charge line, and end the agreement."""
    set_context(session, actor=actor)
    property_id = _one(
        session, "SELECT property_id FROM agreement.agreement WHERE id = :a", a=agreement_id
    )
    end = _start_of(on, _property_tz(session, property_id))
    session.execute(
        text(
            "INSERT INTO agreement.move_event (agreement_id, kind, occurs_on, departure_type) "
            "VALUES (:a, 'move_out', :d, :t)"
        ),
        {"a": agreement_id, "d": on, "t": departure_type},
    )
    session.execute(
        text(
            "UPDATE inventory.occupancy_claim c SET during = tstzrange(lower(c.during), :e, '[)') "
            "FROM agreement.agreement_space s WHERE s.claim_id = c.id AND s.agreement_id = :a"
        ),
        {"e": end, "a": agreement_id},
    )
    session.execute(
        text(
            "UPDATE agreement.charge_schedule SET effective = daterange(lower(effective), :d) "
            "WHERE agreement_id = :a AND (upper_inf(effective) OR upper(effective) > :d) "
            "AND lower(effective) < :d"
        ),
        {"a": agreement_id, "d": on},
    )
    _set_status(session, agreement_id, "ended", ended_on=on, end_reason=departure_type)


def schedule_renewal(session: Session, agreement_id: uuid.UUID) -> uuid.UUID:
    """Open the renewal record for the current term, with outreach and decision dates set
    by the D02 §06 renewal standard."""
    expires = _one(
        session,
        "SELECT upper(term) FROM agreement.current_version(:a)",
        a=agreement_id,
    )
    if expires is None:
        raise ValueError("a month-to-month agreement has no expiry to renew against")
    std = standard_at(session, "service.renewal_outreach")
    return _one(
        session,
        "INSERT INTO agreement.renewal_offer (agreement_id, expires_on, outreach_due, "
        "decision_due) VALUES (:a, :x, :o, :d) RETURNING id",
        a=agreement_id,
        x=expires,
        o=expires - timedelta(days=std.response_target.days),
        d=expires - timedelta(days=std.resolution_target.days),
    )


def renew(
    session: Session,
    agreement_id: uuid.UUID,
    *,
    new_ends_on: date | None,
    notice_days: int | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    """Add a renewal version beginning where the current term ends. It is signed like the
    original; the agreement stays active throughout."""
    set_context(session, actor=actor)
    cur = (
        session.execute(text("SELECT * FROM agreement.current_version(:a)"), {"a": agreement_id})
        .mappings()
        .one()
    )
    start = cur["term"].upper
    return _one(
        session,
        "INSERT INTO agreement.term_version (agreement_id, version, kind, term, month_to_month, "
        "notice_days) VALUES (:a, :v, 'renewal', daterange(:s, :e), :m, :n) RETURNING id",
        a=agreement_id,
        v=cur["version"] + 1,
        s=start,
        e=new_ends_on,
        m=new_ends_on is None,
        n=notice_days if notice_days is not None else cur["notice_days"],
    )
