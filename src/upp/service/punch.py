"""The move-in punch list, item by item (decision 0024).

D02 §06 via decision 0008: the punch list is inspected 48 hours before move-in, and keys are
handed over only when it is 100% complete; the database refuses a move-in otherwise. Field
mode works the list item by item. Each item marked done, or reopened, is an append-only mark
that can carry its photo; the latest mark stands. When the last item is done the inspection
is complete, and only then can the keys be handed over.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.agreement.service import record_move_in
from upp.service.field import MAX_PHOTO, PHOTO_TYPES

# A manufactured home's move-in punch list: 22 items in four areas.
DEFAULT_ITEMS = (
    ("Interior", "Carpet and floors cleaned"),
    ("Interior", "Walls patched and painted"),
    ("Interior", "Windows and screens"),
    ("Interior", "Smoke and CO detectors tested"),
    ("Interior", "Final clean"),
    ("Kitchen", "Range and oven tested"),
    ("Kitchen", "Refrigerator cold and clean"),
    ("Kitchen", "Dishwasher run"),
    ("Kitchen", "Sink and disposal"),
    ("Kitchen", "Cabinets and drawers"),
    ("Kitchen", "Counters and backsplash"),
    ("Kitchen", "Lights and outlets"),
    ("Bath", "Toilet"),
    ("Bath", "Tub and shower"),
    ("Bath", "Sink and vanity"),
    ("Bath", "Exhaust fan"),
    ("Exterior", "Steps and deck"),
    ("Exterior", "Skirting"),
    ("Exterior", "Water heater tested"),
    ("Exterior", "Furnace tested"),
    ("Exterior", "Utility connections"),
    ("Exterior", "Locks rekeyed"),
)


class PunchRefused(ValueError):
    """The mark cannot be recorded as given."""


def items(session: Session, inspection_id: uuid.UUID) -> list[dict]:
    """The list's items in order, each with its standing mark. Created on first use."""
    if not session.execute(
        text("SELECT 1 FROM service.punch_item WHERE inspection_id = :i LIMIT 1"),
        {"i": inspection_id},
    ).scalar():
        for n, (area, label) in enumerate(DEFAULT_ITEMS, start=1):
            session.execute(
                text(
                    "INSERT INTO service.punch_item (inspection_id, position, area, label) "
                    "VALUES (:i, :n, :a, :l)"
                ),
                {"i": inspection_id, "n": n, "a": area, "l": label},
            )
        _count(session, inspection_id)
    return [
        dict(r)
        for r in session.execute(
            text(
                "SELECT p.id, p.position, p.area, p.label, m.id AS mark_id, "
                "coalesce(m.done, false) AS done, m.marked_at, m.photo IS NOT NULL AS has_photo "
                "FROM service.punch_item p LEFT JOIN LATERAL (SELECT * FROM service.punch_mark "
                "x WHERE x.item_id = p.id ORDER BY x.marked_at DESC, x.id DESC LIMIT 1) m "
                "ON true WHERE p.inspection_id = :i ORDER BY p.position"
            ),
            {"i": inspection_id},
        ).mappings()
    ]


def _count(session: Session, inspection_id: uuid.UUID) -> tuple[int, int]:
    """Keep the inspection's counts in step with its items. Returns (done, total)."""
    done, total = session.execute(
        text(
            "SELECT count(*) FILTER (WHERE m.done), count(*) FROM service.punch_item p "
            "LEFT JOIN LATERAL (SELECT done FROM service.punch_mark x WHERE x.item_id = p.id "
            "ORDER BY x.marked_at DESC, x.id DESC LIMIT 1) m ON true "
            "WHERE p.inspection_id = :i"
        ),
        {"i": inspection_id},
    ).one()
    session.execute(
        text("UPDATE service.inspection SET items_total = :t, items_complete = :d WHERE id = :i"),
        {"i": inspection_id, "t": total, "d": done},
    )
    return done, total


def mark(
    session: Session,
    inspection_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    done: bool,
    by_party: uuid.UUID | None,
    photo: bytes | None = None,
    media_type: str | None = None,
    at: datetime | None = None,
) -> bool:
    """Mark one item done or reopen it. Returns True when this completes the list."""
    if photo and (len(photo) > MAX_PHOTO or media_type not in PHOTO_TYPES):
        raise PunchRefused("Photos are JPEG, PNG, WebP or HEIC, up to 15 MB.")
    session.execute(
        text(
            "INSERT INTO service.punch_mark (item_id, done, media_type, photo, marked_at, "
            "by_party) SELECT p.id, :d, :mt, :ph, coalesce(:at, clock_timestamp()), :by "
            "FROM service.punch_item p WHERE p.id = :item AND p.inspection_id = :i"
        ),
        {
            "item": item_id,
            "i": inspection_id,
            "d": done,
            "mt": media_type if photo else None,
            "ph": photo or None,
            "at": at,
            "by": by_party,
        },
    )
    n_done, total = _count(session, inspection_id)
    if total and n_done == total:
        session.execute(
            text(
                "UPDATE service.inspection SET completed_at = coalesce(:at, clock_timestamp()), "
                "by_party = :by WHERE id = :i AND completed_at IS NULL"
            ),
            {"i": inspection_id, "at": at, "by": by_party},
        )
        return True
    return False


def hand_over_keys(session: Session, inspection_id: uuid.UUID, *, at: datetime | None = None):
    """Record the move-in on the day the keys are handed over, in the asset's time zone. The
    database refuses it unless the punch list is 100% complete (D02 §06)."""
    row = session.execute(
        text(
            "SELECT i.agreement_id, pp.time_zone FROM service.inspection i JOIN "
            "inventory.property_profile pp ON pp.entity_id = i.property_id WHERE i.id = :i"
        ),
        {"i": inspection_id},
    ).one()
    when = at or session.execute(text("SELECT clock_timestamp()")).scalar_one()
    return record_move_in(
        session, row.agreement_id, when.astimezone(ZoneInfo(row.time_zone)).date()
    )
