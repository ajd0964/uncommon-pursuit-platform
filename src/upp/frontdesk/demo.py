"""Invented front desk activity for the demonstration (decision 0041). Synthetic only."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

# household index, carrier, held at, description, perishable, received (minutes ago),
# told after (minutes, None = not yet), followed up, outcome (None = waiting), handed to
PACKAGES = [
    (0, "amazon", "Community office", "Medium box", False, 50, None, False, None, None),
    (1, "usps", "Office shelf B", "Padded envelope", False, 3 * 1440 + 90, 12, False, None,
     None),
    (2, "fedex", "Office refrigerator", "Meal kit", True, 95, 6, False, None, None),
    (3, "ups", "Office shelf A", "Large box", False, 1440 + 300, 9, False, "picked_up",
     "R. Household member"),
]  # fmt: skip
# household index, guest, kind, days from today to start, length in days, weekdays, vehicle
PASSES = [
    (0, "Demo Guest Avery", "guest", 0, 1, None, "Blue hatchback"),
    (2, "Demo Caregiver Lee", "caregiver", -14, 120, [1, 3, 5], None),
    (1, "Demo Plumbing Co.", "vendor", 1, 1, None, "White van"),
]
LOG = [
    ("handoff", "Morning shift: two packages on shelf B. Gate code reminder posted.", 600),
    ("decision", "Waived the guest parking fee for a family visiting after a funeral.", 240),
    ("note", "Pool fence latch sticks; service request opened.", 90),
]


def seed(s: Session, prop, homes: list, now: datetime) -> None:
    for i, carrier, held, what, cold, ago, told, followed, outcome, who in PACKAGES:
        if i >= len(homes):
            continue
        at = now - timedelta(minutes=ago)
        s.execute(
            text(
                "INSERT INTO frontdesk.package (property_id, agreement_id, carrier, held_at, "
                "description, perishable, received_at, received_by, notified_at, "
                "followed_up_at, outcome, handed_to, closed_at, closed_by) VALUES (:p, :a, "
                ":c, :h, :d, :x, :at, 'Jordan', :told, :fu, :o, :w, :closed, :cb)"
            ),
            {
                "p": prop, "a": homes[i], "c": carrier, "h": held, "d": what, "x": cold,
                "at": at, "told": at + timedelta(minutes=told) if told is not None else None,
                "fu": at + timedelta(hours=48) if followed else None, "o": outcome, "w": who,
                "closed": now - timedelta(hours=3) if outcome else None,
                "cb": "Jordan" if outcome else None,
            },
        )  # fmt: skip
    # The property's own day, as the front desk reads passes: not the machine's UTC date.
    zone = s.execute(
        text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"), {"p": prop}
    ).scalar_one()
    today = now.astimezone(ZoneInfo(zone)).date()
    for n, (i, guest, kind, start, days, weekdays, car) in enumerate(PASSES):
        if i >= len(homes):
            continue
        s.execute(
            text(
                "INSERT INTO frontdesk.guest_pass (property_id, agreement_id, guest_name, kind, "
                "vehicle, starts_on, ends_on, weekdays, code, created_by) VALUES (:p, :a, :g, "
                ":k, :v, :s, :e, CAST(:w AS smallint[]), :c, 'Jordan')"
            ),
            {
                "p": prop, "a": homes[i], "g": guest, "k": kind, "v": car,
                "s": today + timedelta(days=start),
                "e": today + timedelta(days=start + days - 1), "w": weekdays,
                "c": f"{482910 + n * 1117:06d}",
            },
        )  # fmt: skip
    if len(homes) > 3:
        s.execute(
            text(
                "INSERT INTO frontdesk.visit (property_id, agreement_id, guest_name, kind, "
                "arrived_at, checked_in_by, announced_at) VALUES (:p, :a, 'Demo Visitor Kim', "
                "'guest', :at, 'Jordan', :at)"
            ),
            {"p": prop, "a": homes[3], "at": now - timedelta(minutes=40)},
        )
    for kind, body, ago in LOG:
        s.execute(
            text(
                "INSERT INTO frontdesk.shift_entry (property_id, kind, body, entered_at, "
                "entered_by) VALUES (:p, :k, :b, :at, 'Jordan')"
            ),
            {"p": prop, "k": kind, "b": body, "at": now - timedelta(minutes=ago)},
        )
