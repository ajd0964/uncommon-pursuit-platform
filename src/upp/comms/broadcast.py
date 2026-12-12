"""One message to many households at once (decision 0032).

The team picks who hears it (every household, households that owe, one street, or listed
home sites), the channel and the purpose. Each person on each lease in the audience gets
their own copy, recorded as its own message, so the record of every household shows it and
opt-outs apply person by person.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import (
    CHANNEL_WORDS,
    PURPOSE_WORDS,
    Refused,
    _fair_housing,
    contact,
    may_reach,
    send,
)

HOUSEHOLDS_SQL = """
SELECT a.id AS agreement_id, ap.party_id, sp.code AS site, sp.parent_id AS street_id,
       coalesce((SELECT sum(j.signed_amount) FROM ledger.journal_line j
                  WHERE j.agreement_id = a.id AND j.account_type = 'RECEIVABLE'), 0) AS balance
  FROM agreement.agreement a
  JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee'
       AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date)
  LEFT JOIN LATERAL (SELECT s.code, s.parent_id FROM agreement.agreement_space x
                       JOIN inventory.space s ON s.id = x.space_id
                      WHERE x.agreement_id = a.id ORDER BY s.code LIMIT 1) sp ON true
 WHERE a.property_id = :p AND a.type = 'lot_lease' AND a.status NOT IN ('ended', 'cancelled')
   AND sp.code IS NOT NULL
 ORDER BY sp.code, ap.id
"""


@dataclass
class Audience:
    key: str
    label: str
    people: list[dict] = field(default_factory=list)


def streets(s: Session, property_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT p.id, coalesce(p.name, p.code) AS name FROM inventory.space p "
                "WHERE p.property_id = :p AND p.space_type = 'section' AND p.retired_at IS NULL "
                "AND EXISTS (SELECT 1 FROM inventory.space c WHERE c.parent_id = p.id) "
                "ORDER BY 2"
            ),
            {"p": property_id},
        ).mappings()
    ]


def audience(s: Session, property_id: uuid.UUID, key: str, sites: str = "") -> Audience:
    rows = [dict(r) for r in s.execute(text(HOUSEHOLDS_SQL), {"p": property_id}).mappings()]
    if key == "all":
        return Audience(key, "Every household", rows)
    if key == "owing":
        return Audience(
            key, "Households with an open balance", [r for r in rows if r["balance"] > 0]
        )
    if key.startswith("street:"):
        try:
            sid = uuid.UUID(key.split(":", 1)[1])
        except ValueError as e:
            raise Refused("broadcast_audience") from e
        name = next((x["name"] for x in streets(s, property_id) if x["id"] == sid), None)
        if name is None:
            raise Refused("broadcast_audience")
        return Audience(key, name, [r for r in rows if r["street_id"] == sid])
    if key == "sites":
        wanted = {c.strip().lstrip("0").upper() for c in sites.replace(";", ",").split(",")}
        wanted.discard("")
        if not wanted:
            raise Refused("broadcast_audience")
        picked = [r for r in rows if (r["site"] or "").lstrip("0").upper() in wanted]
        return Audience(
            key,
            "Home sites " + ", ".join(sorted({r["site"] for r in picked}))
            if picked
            else "No matching home sites",
            picked,
        )
    raise Refused("broadcast_audience")


def preview(s: Session, aud: Audience, channel: str, purpose: str) -> dict:
    """How many people it would reach, and why the rest would not hear it."""
    reach = opted = missing = 0
    for r in aud.people:
        if contact(s, r["party_id"], channel) is None:
            missing += 1
        elif not may_reach(s, r["party_id"], purpose, channel):
            opted += 1
        else:
            reach += 1
    households = len({r["agreement_id"] for r in aud.people})
    return {
        "households": households,
        "people": len(aud.people),
        "reach": reach,
        "opted_out": opted,
        "no_contact": missing,
    }


def send_broadcast(
    s: Session,
    sender: Sender,
    *,
    property_id: uuid.UUID,
    aud: Audience,
    channel: str,
    purpose: str,
    body: str,
    subject: str | None = None,
) -> uuid.UUID:
    body, subject = (body or "").strip(), (subject or "").strip() or None
    if channel not in CHANNEL_WORDS or purpose not in PURPOSE_WORDS:
        raise Refused("message_incomplete")
    if not body:
        raise Refused("message_empty")
    if channel == "email" and not subject:
        raise Refused("message_subject")
    if not aud.people:
        raise Refused("broadcast_nobody")
    _fair_housing(subject, body)
    bid = s.execute(
        text(
            "INSERT INTO comms.broadcast (property_id, channel, purpose, audience, "
            "audience_label, subject, body) VALUES (:p, CAST(:c AS identity.channel), :u, :k, "
            ":l, :sub, :b) RETURNING id"
        ),
        {
            "p": property_id,
            "c": channel,
            "u": purpose,
            "k": aud.key,
            "l": aud.label,
            "sub": subject,
            "b": body,
        },
    ).scalar_one()
    for r in aud.people:
        send(
            s,
            sender,
            property_id=property_id,
            agreement_id=r["agreement_id"],
            party_id=r["party_id"],
            channel=channel,
            purpose=purpose,
            body=body,
            subject=subject,
            broadcast_id=bid,
        )
    return bid


def broadcasts(s: Session, property_ids: list[uuid.UUID], limit: int = 50) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT b.*, count(m.id) AS people, "
                "count(m.id) FILTER (WHERE m.status IN ('sent', 'delivered')) AS sent, "
                "count(m.id) FILTER (WHERE m.status = 'logged') AS logged, "
                "count(m.id) FILTER (WHERE m.status = 'suppressed') AS suppressed, "
                "count(m.id) FILTER (WHERE m.status = 'failed') AS failed "
                "FROM comms.broadcast b LEFT JOIN comms.message m ON m.broadcast_id = b.id "
                "WHERE b.property_id = ANY(:ps) GROUP BY b.id ORDER BY b.created_at DESC "
                "LIMIT :n"
            ),
            {"ps": list(property_ids), "n": limit},
        ).mappings()
    ]
