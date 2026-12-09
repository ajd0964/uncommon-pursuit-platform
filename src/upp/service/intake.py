"""Service intake from any channel (decision 0065; D16 §03 Rule 2 Accept Every Channel).

A need arrives in someone's own words: a text, an email, a call, a voicemail, a letter, a
word at the office. It is kept as it arrived, with the time it reached us, until a named
team member files it as a service request or closes it with the reason. The request keeps
the person's words and takes the arrival time as its reported time, so its D02 §06 clock
runs from when the person asked, not from when the team got to it.

Nothing here depends on AI. Where register feature A28 is switched on, `upp.ai.intake`
proposes the category and summary for the person filing it; where it is off, they file it
from the words alone."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.service.service import report_issue

# What a team member can file an intake as. The office's own categories (online reviews,
# tours, rights requests, preventive work) arrive by their own routes.
FILE_AS = (
    ("routine_maintenance", "Something needs fixing"),
    ("emergency_maintenance", "Emergency: water, gas, electrical or safety"),
    ("resident_inquiry", "A question for the office"),
    ("noise_neighbor", "A neighbor concern"),
    ("package", "A package delivery"),
    ("other", "Something else"),
)
CHANNELS = (
    ("text", "Text message"),
    ("email", "Email"),
    ("phone", "Phone call"),
    ("voicemail", "Voicemail"),
    ("in_person", "In person"),
    ("letter", "Letter or note"),
    ("staff_observed", "Noticed by the team"),
)
CLOSE_REASONS = (
    ("not_service", "Not a service need (a thank-you, or handled in the conversation)"),
    ("already_filed", "Already filed as a request"),
)
# A comms message's channel, as an intake channel.
FROM_MESSAGE = {"sms": "text", "email": "email", "voice": "phone"}


class IntakeRefused(ValueError):
    """An intake the platform does not record, in words a person can act on."""


def record(
    session: Session,
    *,
    property_id: uuid.UUID,
    channel: str,
    their_words: str,
    received_at: datetime | None = None,
    party_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    source_message_id: uuid.UUID | None = None,
) -> uuid.UUID:
    words = (their_words or "").strip()
    if not words:
        raise IntakeRefused("Write down what they said, in their words.")
    if channel not in dict(CHANNELS):
        raise IntakeRefused("Say how it reached us.")
    return session.execute(
        text(
            "INSERT INTO service.intake (property_id, channel, their_words, party_id, "
            "agreement_id, source_message_id, received_at) VALUES (:p, :c, :w, :party, :a, "
            ":m, coalesce(:at, clock_timestamp())) RETURNING id"
        ),
        {
            "p": property_id,
            "c": channel,
            "w": words,
            "party": party_id,
            "a": agreement_id,
            "m": source_message_id,
            "at": received_at,
        },
    ).scalar_one()


INTAKE_SQL = """
SELECT n.*, o.issue_id, o.closed_reason, o.decided_at, o.decided_by,
       coalesce((SELECT concat_ws(' ', p.given_name, p.family_name) FROM identity.party p
                  WHERE p.id = n.party_id),
                (SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & '
                                   ORDER BY ap.id)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = n.agreement_id AND ap.role = 'lessee')) AS who,
       (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
           ON sp.id = s.space_id WHERE s.agreement_id = n.agreement_id
         ORDER BY sp.code LIMIT 1) AS site,
       (SELECT m.channel::text FROM comms.message m WHERE m.id = n.source_message_id)
           AS source_channel,
       (SELECT e.thread_id FROM comms.email e WHERE e.message_id = n.source_message_id)
           AS source_thread_id
  FROM service.intake n LEFT JOIN service.intake_outcome o ON o.intake_id = n.id
"""


def get(session: Session, intake_id: uuid.UUID) -> dict | None:
    row = session.execute(text(INTAKE_SQL + " WHERE n.id = :i"), {"i": intake_id}).first()
    return dict(row._mapping) if row else None


def waiting(session: Session, props: list[uuid.UUID]) -> list[dict]:
    """Intakes no one has filed or closed, oldest first: the longest wait is the most late."""
    return [
        dict(r._mapping)
        for r in session.execute(
            text(
                INTAKE_SQL + " WHERE n.property_id = ANY(:p) AND o.intake_id IS NULL "
                "ORDER BY n.received_at"
            ),
            {"p": props},
        )
    ]


def decided(session: Session, props: list[uuid.UUID], limit: int = 30) -> list[dict]:
    return [
        dict(r._mapping)
        for r in session.execute(
            text(
                INTAKE_SQL + " WHERE n.property_id = ANY(:p) AND o.intake_id IS NOT NULL "
                "ORDER BY o.decided_at DESC LIMIT :n"
            ),
            {"p": props, "n": limit},
        )
    ]


def file_request(
    session: Session,
    intake_id: uuid.UUID,
    *,
    category: str,
    summary: str,
    agreement_id: uuid.UUID | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    """File the intake as a service request in the person's words, its clock from arrival."""
    n = get(session, intake_id)
    if n is None:
        raise IntakeRefused("That intake is not here.")
    if n["decided_at"] is not None:
        raise IntakeRefused("That intake was already decided.")
    if category not in dict(FILE_AS):
        raise IntakeRefused("Choose what kind of request it is.")
    summary = " ".join((summary or "").split())
    if not summary:
        raise IntakeRefused("Give the request a one-line summary.")
    agreement_id = n["agreement_id"] or agreement_id
    party_id = n["party_id"]
    if party_id is None and agreement_id is not None:
        party_id = session.execute(
            text(
                "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
                "AND role = 'lessee' ORDER BY id LIMIT 1"
            ),
            {"a": agreement_id},
        ).scalar()
    issue = report_issue(
        session,
        property_id=n["property_id"],
        category=category,
        channel=n["channel"],
        summary=summary[:200],
        their_words=n["their_words"],
        party_id=party_id,
        agreement_id=agreement_id,
        reported_at=n["received_at"],
        actor=actor,
    )
    session.execute(
        text("INSERT INTO service.intake_outcome (intake_id, issue_id) VALUES (:i, :s)"),
        {"i": intake_id, "s": issue.id},
    )
    return issue.id


def close(session: Session, intake_id: uuid.UUID, reason: str) -> None:
    words = dict(CLOSE_REASONS).get(reason)
    if words is None:
        raise IntakeRefused("Say why it is not becoming a request.")
    n = get(session, intake_id)
    if n is None:
        raise IntakeRefused("That intake is not here.")
    if n["decided_at"] is not None:
        raise IntakeRefused("That intake was already decided.")
    session.execute(
        text("INSERT INTO service.intake_outcome (intake_id, closed_reason) VALUES (:i, :r)"),
        {"i": intake_id, "r": reason},
    )


def from_message(session: Session, message_id: uuid.UUID) -> dict | None:
    """What an intake taken from a message on the record starts with: the words (a call's
    latest transcript, otherwise the message itself), how and when it reached us, and who
    sent it."""
    row = session.execute(
        text(
            "SELECT m.id, m.property_id, m.channel::text AS channel, m.direction, m.body, "
            "m.created_at, m.party_id, m.agreement_id, "
            "(SELECT t.words FROM comms.call_recording r JOIN comms.call_transcript t "
            "   ON t.recording_id = r.id WHERE r.message_id = m.id "
            "  ORDER BY t.created_at DESC LIMIT 1) AS heard "
            "FROM comms.message m WHERE m.id = :m"
        ),
        {"m": message_id},
    ).first()
    if row is None:
        return None
    return {
        "source_message_id": row.id,
        "property_id": row.property_id,
        "channel": FROM_MESSAGE.get(row.channel, "phone"),
        "their_words": row.heard or row.body,
        "received_at": row.created_at,
        "party_id": row.party_id,
        "agreement_id": row.agreement_id,
    }


def latest_inbound(session: Session, thread_id: uuid.UUID) -> uuid.UUID | None:
    """The last message the other side sent in an email conversation."""
    return session.execute(
        text(
            "SELECT m.id FROM comms.email e JOIN comms.message m ON m.id = e.message_id "
            "WHERE e.thread_id = :t AND m.direction = 'in' ORDER BY m.created_at DESC LIMIT 1"
        ),
        {"t": thread_id},
    ).scalar()
