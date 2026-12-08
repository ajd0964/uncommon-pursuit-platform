"""Invented Digest editions for the demonstration (decision 0044). Synthetic only."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.digest.service import recipients

PAST = [
    (1, [("weather", "A hard frost is expected overnight. Please leave a tap dripping."),
         ("event", "Coffee with the team at the clubhouse, 9 to 10 in the morning.")]),
    (2, [("maintenance", "The pool fence latch is being replaced between 10 and noon."),
         ("partner", "Maple Street Bakery opens at 6 tomorrow with fresh cider donuts.")]),
    (4, [("announcement", "Leaf pickup runs along Oak and Birch from 8 in the morning.")]),
    (5, [("move_in", "We welcome the Ortega household to the neighborhood tomorrow.")]),
]  # fmt: skip
TOMORROW = [
    ("event", "Our winter lights walk starts at the clubhouse at 6. Cocoa is on us."),
    ("maintenance", "The front entry gate will be open from 9 to 11 while it is serviced."),
]


def seed(s: Session, prop, now: datetime) -> None:
    tz = ZoneInfo(
        s.execute(
            text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"),
            {"p": prop},
        ).scalar_one()
    )
    today = now.astimezone(tz).date()
    readers = [r for r in recipients(s.connection(), prop) if r["frequency"] == "daily"]
    plan = [(ago, today - timedelta(days=ago - 1), entries) for ago, entries in PAST]
    plan.append((None, today + timedelta(days=1), TOMORROW))
    for ago, day, entries in plan:
        eid = s.execute(
            text(
                "INSERT INTO digest.edition (property_id, for_day, created_by) VALUES "
                "(:p, :d, 'Jordan') RETURNING id"
            ),  # fmt: skip
            {"p": prop, "d": day},
        ).scalar_one()
        for cat, body in entries:
            s.execute(
                text(
                    "INSERT INTO digest.item (edition_id, category, body, added_by) VALUES "
                    "(:e, :c, :b, 'Jordan')"
                ),  # fmt: skip
                {"e": eid, "c": cat, "b": body},
            )
        if ago is not None:  # sent at 7 the evening before its day
            sent = datetime.combine(day - timedelta(days=1), time(19, 0), tz)
            s.execute(
                text(
                    "UPDATE digest.edition SET send_at = :t, published_at = :t, "
                    "published_by = 'Jordan', sent_at = :t WHERE id = :e"
                ),  # fmt: skip
                {"e": eid, "t": sent},
            )
            for r in readers:
                s.execute(
                    text(
                        "INSERT INTO digest.delivery (edition_id, party_id, channel, status) "
                        "VALUES (:e, :p, :c, 'logged')"
                    ),  # fmt: skip
                    {
                        "e": eid,
                        "p": r["party_id"],
                        "c": "sms" if r["channel"] == "sms" else "email",
                    },
                )
