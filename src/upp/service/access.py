"""How the resident wants us to come in, and when (decision 0050).

Every request can carry the resident's entry permission, the times that suit them, any pets
in the home and a note for the technician. A change is a new row; the latest is in force.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.service.field import MAX_PHOTO, PHOTO_TYPES

ENTRY = {
    "may_enter": "You may come in if I'm not home",
    "call_first": "Call me first",
    "be_home": "I'd like to be home",
}
# What the team reads: short, so it fits a pill on the request and the field phone.
ENTRY_SHORT = {"may_enter": "May Enter", "call_first": "Call First", "be_home": "Resident Home"}
ENTRY_TONE = {"may_enter": "ok", "call_first": "attn", "be_home": "attn"}
WINDOWS = {
    "weekday_morning": "Weekday mornings, 8 to noon",
    "weekday_afternoon": "Weekday afternoons, noon to 5",
    "weekday_evening": "Weekday evenings, 5 to 7",
    "saturday_morning": "Saturday mornings, 9 to noon",
}
WINDOWS_SHORT = {
    "weekday_morning": "Weekday AM",
    "weekday_afternoon": "Weekday PM",
    "weekday_evening": "Weekday Evening",
    "saturday_morning": "Saturday AM",
}
MOST_PHOTOS = 3  # a resident attaches up to three photos to a request


class AccessRefused(ValueError):
    """A detail the record cannot hold, in words the resident can act on."""


def set_access(
    s: Session,
    issue_id: uuid.UUID,
    *,
    entry: str,
    windows: list[str],
    pets: str | None,
    note: str | None,
    by_party: uuid.UUID,
) -> uuid.UUID:
    if entry not in ENTRY:
        raise AccessRefused("Tell us how you'd like us to come in.")
    chosen = [w for w in WINDOWS if w in set(windows)]
    pets = (pets or "").strip() or None
    note = (note or "").strip() or None
    if pets and len(pets) > 200:
        raise AccessRefused("Keep the note about pets to 200 characters.")
    if note and len(note) > 400:
        raise AccessRefused("Keep the note for the technician to 400 characters.")
    return s.execute(
        text(
            "INSERT INTO service.issue_access (issue_id, entry, windows, pets, note, by_party) "
            "VALUES (:i, :e, :w, :p, :n, :b) RETURNING id"
        ),
        {"i": issue_id, "e": entry, "w": chosen, "p": pets, "n": note, "b": by_party},
    ).scalar_one()


def access_now(s: Session, issue_id: uuid.UUID) -> dict | None:
    """The details in force, with the words both doors show."""
    r = (
        s.execute(
            text(
                "SELECT entry, windows, pets, note, created_at FROM service.issue_access_now "
                "WHERE issue_id = :i"
            ),
            {"i": issue_id},
        )
        .mappings()
        .first()
    )
    if r is None:
        return None
    a = dict(r)
    a["entry_words"] = ENTRY[a["entry"]]
    a["entry_short"] = ENTRY_SHORT[a["entry"]]
    a["tone"] = ENTRY_TONE[a["entry"]]
    a["window_words"] = [WINDOWS[w] for w in a["windows"]]
    a["window_short"] = [WINDOWS_SHORT[w] for w in a["windows"]]
    return a


def add_resident_photo(
    s: Session, issue_id: uuid.UUID, *, content: bytes, media_type: str, by_party: uuid.UUID
) -> uuid.UUID:
    if media_type not in PHOTO_TYPES:
        raise AccessRefused("Photos can be JPEG, PNG, WebP or HEIC.")
    if not content or len(content) > MAX_PHOTO:
        raise AccessRefused("Each photo can be up to 15 MB.")
    have = s.execute(
        text("SELECT count(*) FROM service.issue_photo WHERE issue_id = :i AND by_party = :b"),
        {"i": issue_id, "b": by_party},
    ).scalar_one()
    if have >= MOST_PHOTOS:
        raise AccessRefused(f"A request holds up to {MOST_PHOTOS} of your photos.")
    return s.execute(
        text(
            "INSERT INTO service.issue_photo (issue_id, stage, media_type, content, by_party) "
            "VALUES (:i, 'before', :m, :c, :b) RETURNING id"
        ),
        {"i": issue_id, "m": media_type, "c": content, "b": by_party},
    ).scalar_one()


def photos(s: Session, issue_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT id, stage, taken_at, by_party FROM service.issue_photo "
                "WHERE issue_id = :i ORDER BY stage DESC, taken_at"
            ),
            {"i": issue_id},
        ).mappings()
    ]


def rating_link(s: Session, issue_id: uuid.UUID, party_id: uuid.UUID, today) -> uuid.UUID | None:
    """The open service survey for this request, if one went out: the rating on every closed
    job is the service survey (decision 0039), linked here rather than asked twice."""
    return s.execute(
        text(
            "SELECT i.id FROM survey.invitation i WHERE i.party_id = :p AND i.reason = "
            "'service' AND i.subject_id = :s AND i.expires_on >= :t AND NOT EXISTS "
            "(SELECT 1 FROM survey.response r WHERE r.invitation_id = i.id) LIMIT 1"
        ),
        {"p": party_id, "s": issue_id, "t": today},
    ).scalar()
