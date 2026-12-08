"""A service request worked on site (decision 0021).

Each step is one entry on the request's append-only history, or one photo: arrived, before
photos, what was found, parts used, after photos, and the resident's sign-off or the note
left at the door. Arriving on site counts as the first response when none has been
recorded, because the resident has been answered in person. A request is resolved on site
only when the team member has arrived, an after photo shows the work, and the resident has
signed or a note was left; the clocks stay as they were fixed when it was reported."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.service.service import _event, resolve, respond

PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic"}
MAX_PHOTO = 15_000_000


class FieldStepMissing(ValueError):
    """A step the request needs before it can be resolved on site."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__("Still to do: " + ", ".join(missing))


@dataclass
class Visit:
    arrived_at: object = None
    arrived_by: str | None = None
    found: list[dict] = field(default_factory=list)
    parts: list[dict] = field(default_factory=list)
    before: list[dict] = field(default_factory=list)
    sent: list[dict] = field(default_factory=list)  # photos the resident sent with the request
    after: list[dict] = field(default_factory=list)
    signed: dict | None = None
    note_left: dict | None = None
    # Preventive work (decision 0043): its checklist stands in for the after photo, and the
    # resident's sign-off is asked only when the work is at a home site.
    preventive: bool = False
    at_home_site: bool = True
    checklist_open: int = 0

    @property
    def missing(self) -> list[str]:
        out = []
        if self.arrived_at is None:
            out.append("arrive")
        if self.preventive:
            if self.checklist_open:
                out.append("the checklist")
        elif not self.after:
            out.append("an after photo")
        if self.at_home_site and self.signed is None and self.note_left is None:
            out.append("the resident's sign-off or a note left")
        return out


def visit(session: Session, issue_id: uuid.UUID) -> Visit:
    v = Visit()
    pmo = (
        session.execute(
            text(
                "SELECT o.id, i.space_id FROM service.pm_occurrence o JOIN service.service_issue i "
                "ON i.id = o.issue_id WHERE o.issue_id = :i"
            ),
            {"i": issue_id},
        )
        .mappings()
        .one_or_none()
    )
    if pmo is not None:
        from upp.service import pm

        v.preventive = True
        v.at_home_site = pmo["space_id"] is not None
        v.checklist_open = len(pm.open_steps(session, pmo["id"]))
    for e in session.execute(
        text(
            "SELECT e.kind, e.note, e.at, concat_ws(' ', p.given_name, p.family_name) AS who "
            "FROM service.issue_event e LEFT JOIN identity.party p ON p.id = e.by_party "
            "WHERE e.issue_id = :i AND e.kind IN ('arrived', 'found', 'parts', 'signed', "
            "'note_left') ORDER BY e.at, e.id"
        ),
        {"i": issue_id},
    ).mappings():
        row = dict(e)
        if e["kind"] == "arrived" and v.arrived_at is None:
            v.arrived_at, v.arrived_by = e["at"], e["who"]
        elif e["kind"] == "found":
            v.found.append(row)
        elif e["kind"] == "parts":
            v.parts.append(row)
        elif e["kind"] == "signed":
            v.signed = row
        elif e["kind"] == "note_left":
            v.note_left = row
    for p in session.execute(
        text(
            "SELECT ph.id, ph.stage, ph.taken_at, (ph.by_party IS NOT DISTINCT FROM i.party_id "
            "AND i.party_id IS NOT NULL) AS theirs FROM service.issue_photo ph JOIN "
            "service.service_issue i ON i.id = ph.issue_id WHERE ph.issue_id = :i "
            "ORDER BY ph.taken_at, ph.id"
        ),
        {"i": issue_id},
    ).mappings():
        # The resident's own photos (decision 0048) are what they sent, not the visit's
        # before photo: the technician still takes their own.
        if p["theirs"]:
            v.sent.append(dict(p))
        else:
            (v.before if p["stage"] == "before" else v.after).append(dict(p))
    return v


def arrive(
    session: Session, issue_id: uuid.UUID, *, by_party: uuid.UUID, at: datetime | None = None
) -> bool:
    """Record arrival. Returns True when this also recorded the first response."""
    status = session.execute(
        text("SELECT status::text FROM service.service_issue WHERE id = :i"), {"i": issue_id}
    ).scalar_one()
    if visit(session, issue_id).arrived_at is not None:
        return False
    _event(session, issue_id, "arrived", None, by_party, at)
    if status == "open":
        respond(session, issue_id, note="Arrived on site.", by_party=by_party, at=at)
        return True
    return False


def note(
    session: Session,
    issue_id: uuid.UUID,
    kind: str,
    words: str,
    *,
    by_party,
    at: datetime | None = None,
) -> None:
    if kind not in ("found", "parts", "signed", "note_left"):
        raise ValueError(kind)
    words = words.strip()
    if not words:
        raise ValueError("A note needs words.")
    _event(session, issue_id, kind, words, by_party, at)


def add_photo(
    session: Session,
    issue_id: uuid.UUID,
    *,
    stage: str,
    content: bytes,
    media_type: str,
    by_party: uuid.UUID,
    at: datetime | None = None,
) -> uuid.UUID:
    if media_type not in PHOTO_TYPES:
        raise ValueError("Photos are JPEG, PNG, WebP or HEIC.")
    if not content or len(content) > MAX_PHOTO:
        raise ValueError("A photo is up to 15 MB.")
    return session.execute(
        text(
            "INSERT INTO service.issue_photo (issue_id, stage, media_type, content, by_party, "
            "taken_at) VALUES (:i, :s, :m, :c, :b, coalesce(:at, clock_timestamp())) RETURNING id"
        ),
        {"i": issue_id, "s": stage, "m": media_type, "c": content, "b": by_party, "at": at},
    ).scalar_one()


def resolve_on_site(
    session: Session,
    issue_id: uuid.UUID,
    *,
    words: str,
    by_party: uuid.UUID,
    at: datetime | None = None,
) -> bool:
    """Resolve once every field step is done. Returns True when the resolution clock was
    met; raises FieldStepMissing naming what is still to do."""
    v = visit(session, issue_id)
    if v.missing:
        raise FieldStepMissing(v.missing)
    if v.preventive:
        from upp.service import pm

        o = pm.occurrence_for_issue(session, issue_id)
        pm.complete(session, o["id"], by_party=by_party, words=words, at=at)
        return True
    return resolve(
        session, issue_id, note=words.strip() or "Resolved on site.", by_party=by_party, at=at
    )
