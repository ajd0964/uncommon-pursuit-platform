"""Sending, receiving and opting out (decision 0032).

A message goes to one person on a lease, by one channel, for one purpose:
- account: the household's account, service requests, inspections and one-to-one messages
  from the office;
- community: community news and events, sent as broadcasts;
- survey: an invitation to answer a survey (decision 0039);
- legal: notices the lease or the law requires. These are never suppressed by an opt-out,
  except that no text goes to a number that replied STOP (the carriers block it; the notice
  goes by another method).

Every attempt is recorded, including the ones not sent (suppressed, with the reason), so the
record shows what the household was and was not told.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender

CHANNELS = (("sms", "Text"), ("email", "Email"), ("voice", "Call"))
CHANNEL_WORDS = dict(CHANNELS)
PURPOSES = (
    ("account", "Account and service"),
    ("community", "Community news"),
    ("legal", "Required notice"),
    ("survey", "Surveys"),
)
PURPOSE_WORDS = dict(PURPOSES)
OPTIONAL = ("account", "community", "survey")  # the purposes a person may opt out of
STATUS_WORDS = {
    "logged": "Logged, not sent",
    "sent": "Sent",
    "delivered": "Delivered",
    "failed": "Failed",
    "suppressed": "Not sent",
    "received": "Received",
}
LONGEST_TEXT = 1600  # characters; Twilio's limit for one message body


CALL_NOTE = "Call notes written by the team member"


def status_label(m: dict) -> str:
    """The status as the team reads it; a call noted by hand is "Noted", not "not sent"."""
    if m["channel"] == "voice" and m.get("through_platform"):
        return {
            "logged": "Simulated",
            "sent": "Placed",
            "delivered": "Completed",
            "received": "Received",
        }.get(m["status"], STATUS_WORDS[m["status"]])
    if m["channel"] == "voice" and m["status_reason"] == CALL_NOTE:
        return "Noted"
    if m["channel"] == "voice" and m["direction"] == "in" and not m.get("provider"):
        return "Noted"
    return STATUS_WORDS[m["status"]]


class Refused(Exception):
    """The message cannot be sent as asked. The argument is the console's message key."""


def _fair_housing(*words) -> None:
    """Outgoing words never state a preference the fair housing laws forbid (decision
    0053). The console reads and logs them first (upp.fairhousing.service.guard, which
    knows a verified 55-and-over community); this is the floor under every sender."""
    from upp.fairhousing.service import WordingHeld, floor

    try:
        floor(*words)
    except WordingHeld:
        raise Refused("message_fair_housing") from None


@dataclass
class Result:
    id: uuid.UUID
    status: str
    reason: str | None


def contact(s: Session, party_id: uuid.UUID, channel: str) -> str | None:
    """The number or address to use: texts go only to a number held as mobile; calls to a
    voice number, else the mobile one; email to an email address. The newest one wins."""
    wanted = {"sms": ["sms"], "voice": ["voice", "sms"], "email": ["email"]}[channel]
    for ch in wanted:
        v = s.execute(
            text(
                "SELECT value FROM identity.contact_point WHERE party_id = :p AND channel = "
                "CAST(:c AS identity.channel) AND retired_at IS NULL ORDER BY created_at DESC "
                "LIMIT 1"
            ),
            {"p": party_id, "c": ch},
        ).scalar()
        if v:
            return v
    # A vendor's business number and email live on its register row (decisions 0026, 0078).
    column = {"sms": "phone", "voice": "phone", "email": "email"}[channel]
    return s.execute(
        text(f"SELECT {column} FROM service.vendor WHERE party_id = :p AND retired_at IS NULL"),
        {"p": party_id},
    ).scalar()


def may_reach(s: Session, party_id: uuid.UUID, purpose: str, channel: str) -> bool:
    return bool(
        s.execute(
            text("SELECT comms.may_reach(:p, :u, CAST(:c AS identity.channel))"),
            {"p": party_id, "u": purpose, "c": channel},
        ).scalar()
    )


def send(
    s: Session,
    sender: Sender,
    *,
    property_id: uuid.UUID,
    agreement_id: uuid.UUID | None,
    party_id: uuid.UUID,
    channel: str,
    purpose: str,
    body: str,
    subject: str | None = None,
    broadcast_id: uuid.UUID | None = None,
) -> Result:
    body = (body or "").strip()
    subject = (subject or "").strip() or None
    if channel not in CHANNEL_WORDS or purpose not in PURPOSE_WORDS:
        raise Refused("message_incomplete")
    if not body:
        raise Refused("message_empty")
    if channel == "sms" and len(body) > LONGEST_TEXT:
        raise Refused("message_too_long")
    if channel == "email" and not subject:
        raise Refused("message_subject")
    if broadcast_id is None:  # a broadcast's words were read once, before the first send
        _fair_housing(subject, body)
    to = contact(s, party_id, channel)
    if to is None:
        status, reason, outcome = "suppressed", _no_contact(channel), None
    elif not may_reach(s, party_id, purpose, channel):
        status, reason, outcome = "suppressed", _opted_out(purpose, channel), None
    else:
        outcome = sender.send(channel, to, body, subject)
        status, reason = outcome.status, outcome.reason
    row = s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
            "direction, purpose, to_value, from_value, subject, body, status, status_reason, "
            "provider, provider_id, broadcast_id) VALUES (:prop, :p, :a, "
            "CAST(:c AS identity.channel), 'out', :u, :to, :fr, :sub, :b, :st, :why, :pv, "
            ":pid, :bc) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": party_id,
            "a": agreement_id,
            "c": channel,
            "u": purpose,
            "to": to,
            "fr": outcome.from_value if outcome else None,
            "sub": subject,
            "b": body,
            "st": status,
            "why": reason,
            "pv": outcome.provider if outcome else None,
            "pid": outcome.provider_id if outcome else None,
            "bc": broadcast_id,
        },
    ).scalar_one()
    return Result(row, status, reason)


def log_call(
    s: Session,
    *,
    property_id: uuid.UUID,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID,
    direction: str,
    notes: str,
) -> uuid.UUID:
    """A call made or taken on the team member's own phone, written up afterwards."""
    notes = (notes or "").strip()
    if direction not in ("out", "in") or not notes:
        raise Refused("call_incomplete")
    number = contact(s, party_id, "voice")
    return s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
            "direction, purpose, to_value, from_value, body, status, status_reason) VALUES "
            "(:prop, :p, :a, 'voice', :d, 'account', :to, :fr, :b, :st, :why) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": party_id,
            "a": agreement_id,
            "d": direction,
            "to": number if direction == "out" else None,
            "fr": number if direction == "in" else None,
            "b": notes,
            "st": "logged" if direction == "out" else "received",
            "why": CALL_NOTE if direction == "out" else None,
        },
    ).scalar_one()


def set_preference(
    s: Session, party_id: uuid.UUID, purpose: str, channel: str, allowed: bool, evidence: str
) -> None:
    """Opt a person out of (or back into) one purpose on one channel. Never deletes: a new
    row in the consent ledger stands over the old one."""
    if purpose not in OPTIONAL or channel not in CHANNEL_WORDS:
        raise Refused("preference_unknown")
    s.execute(
        text(
            "INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence) "
            "VALUES (:p, :u, CAST(:c AS identity.channel), :g, :e)"
        ),
        {"p": party_id, "u": purpose, "c": channel, "g": allowed, "e": evidence},
    )


def preferences(s: Session, party_ids: list[uuid.UUID]) -> dict:
    """For each person: {(purpose, channel): allowed}, plus 'stopped' when they replied STOP
    by text and have not replied START since."""
    out: dict = {}
    for pid in party_ids:
        grid = {}
        for u in OPTIONAL:
            for c, _ in CHANNELS:
                grid[(u, c)] = may_reach(s, pid, u, c)
        stopped = s.execute(
            text(
                "SELECT NOT granted FROM identity.consent WHERE party_id = :p AND purpose = "
                "'sms_stop' AND channel = 'sms' ORDER BY recorded_at DESC, id DESC LIMIT 1"
            ),
            {"p": pid},
        ).scalar()
        out[pid] = {"grid": grid, "stopped": bool(stopped)}
    return out


def messages_for(s: Session, agreement_id: uuid.UUID, limit: int = 400) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT m.*, concat_ws(' ', p.given_name, p.family_name) AS person, "
                "l.recording_id, l.words AS heard, l.through_platform, e.thread_id "
                "FROM comms.message m LEFT JOIN identity.party p ON p.id = m.party_id "
                "LEFT JOIN comms.call_log l ON l.id = m.id "
                "LEFT JOIN comms.email e ON e.message_id = m.id "
                "WHERE (m.agreement_id = :a OR m.id IN (SELECT f.message_id FROM "
                "comms.call_filing f WHERE f.agreement_id = :a) OR e.thread_id IN (SELECT "
                "t.id FROM comms.email_thread t WHERE t.agreement_id = :a)) "
                "ORDER BY m.created_at DESC, m.id DESC LIMIT :n"
            ),
            {"a": agreement_id, "n": limit},
        ).mappings()
    ]


def _no_contact(channel: str) -> str:
    return {
        "sms": "No mobile number on file",
        "voice": "No phone number on file",
        "email": "No email address on file",
    }[channel]


def _opted_out(purpose: str, channel: str) -> str:
    return f"Opted out of {PURPOSE_WORDS[purpose].lower()} by {CHANNEL_WORDS[channel].lower()}"
