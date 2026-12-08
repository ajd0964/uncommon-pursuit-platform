"""The front desk (decision 0041).

Packages: the desk logs each package for a household and tells the household at once
(D02 §06: within 30 minutes of receipt; D16: "The package notification fires within seconds
of arrival"). One still waiting after 48 hours gets a follow-up (register F06.09; D16
Package Management). The household may ask for it to be brought to the door. It leaves the
desk picked up, delivered or returned.

Guests: a household or the team registers a guest ahead for a run of days, and, if set, only
some weekdays; the guest gives the desk a six-digit code. At arrival the desk checks the
guest in, with or without a pass, and the household is told (D16: "Sarah Mitchell is here
to see you.").

The shift log carries what the next shift must know (D02 §06 Empowerment Architecture).

Messages go through the platform's messaging (decision 0032) for the account purpose, so
each person's channel choices and opt-outs hold, and the text follows the D16 Register
examples. Nothing here is promotional (D16: package arrivals and visitor announcements are
among the few things the app may send).
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import Refused as SendRefused
from upp.comms.service import send

CARRIERS = (
    ("usps", "USPS"),
    ("ups", "UPS"),
    ("fedex", "FedEx"),
    ("amazon", "Amazon"),
    ("dhl", "DHL"),
    ("ontrac", "OnTrac"),
    ("other", "Other"),
)
CARRIER_WORDS = dict(CARRIERS)
KINDS = (
    ("guest", "Guest"),
    ("vendor", "Vendor"),
    ("caregiver", "Caregiver"),
    ("delivery", "Delivery"),
    ("other", "Other"),
)
KIND_WORDS = dict(KINDS)
OUTCOMES = (("picked_up", "Picked up"), ("delivered", "Delivered to the door"),
            ("returned", "Returned to sender"))  # fmt: skip
OUTCOME_WORDS = dict(OUTCOMES)
ENTRY_KINDS = (
    ("note", "Note"),
    ("handoff", "Shift handoff"),
    ("visitor", "Visitor"),
    ("decision", "Decision"),
    ("incident", "Incident"),
)
ENTRY_WORDS = dict(ENTRY_KINDS)
WEEKDAYS = ((1, "Mon"), (2, "Tue"), (3, "Wed"), (4, "Thu"), (5, "Fri"), (6, "Sat"), (7, "Sun"))

NOTIFY_WITHIN = timedelta(minutes=30)  # D02 §06 Package delivery notification
FOLLOW_UP_AFTER = timedelta(hours=48)  # F06.09; D16 Package Management
LONGEST_PASS_DAYS = 366
LOG_DAYS = 3  # the shift log shows this many days


class DeskRefused(ValueError):
    """Something the desk will not record, with the reason in the team's words."""


@dataclass
class Told:
    """Whom a message reached: sent or logged counts as told; the rest did not go."""

    told: int
    not_told: int


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def _clean(v: str | None, limit: int) -> str | None:
    v = " ".join((v or "").split())
    return v[:limit] if v else None


def _household(conn, property_id: uuid.UUID, agreement_id) -> uuid.UUID:
    try:
        aid = uuid.UUID(str(agreement_id))
    except (TypeError, ValueError):
        raise DeskRefused("Please choose the household.") from None
    ok = _q(
        conn,
        "SELECT 1 FROM agreement.agreement WHERE id = :a AND property_id = :p "
        "AND status NOT IN ('cancelled', 'ended')",
        a=aid,
        p=property_id,
    ).scalar()
    if not ok:
        raise DeskRefused("That household is not living here.")
    return aid


def households(conn, property_id: uuid.UUID) -> list[dict]:
    """Every current household, by home site, for the desk's pickers."""
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT a.id, (SELECT sp.code FROM agreement.agreement_space s JOIN "
            "inventory.space sp ON sp.id = s.space_id WHERE s.agreement_id = a.id "
            "ORDER BY sp.code LIMIT 1) AS site, coalesce((SELECT string_agg(concat_ws(' ', "
            "p.given_name, p.family_name), ' & ' ORDER BY p.family_name, p.given_name) "
            "FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
            "WHERE ap.agreement_id = a.id AND ap.role = 'lessee' AND (upper_inf(ap.valid) "
            "OR upper(ap.valid) > current_date)), '') AS names FROM agreement.agreement a "
            "WHERE a.property_id = :p AND a.status IN ('active', 'notice_given', "
            "'pending_signature') ORDER BY 2 NULLS LAST, 3",
            p=property_id,
        ).mappings()
        if r["site"]
    ]


def _lessees(conn, agreement_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT p.id, p.given_name FROM agreement.agreement_party ap JOIN identity.party p "
            "ON p.id = ap.party_id WHERE ap.agreement_id = :a AND ap.role = 'lessee' "
            "AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date) ORDER BY p.id",
            a=agreement_id,
        ).mappings()
    ]


def _greeting(now: datetime) -> str:
    h = now.hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def _tell(s: Session, sender: Sender, *, property_id, agreement_id, body_for, subject) -> Told:
    """Text each person on the lease, or email them where texting is not possible."""
    told = not_told = 0
    for person in _lessees(s.connection(), agreement_id):
        body = body_for(person["given_name"])
        result = None
        for channel in ("sms", "email"):
            try:
                with s.begin_nested():
                    result = send(
                        s,
                        sender,
                        property_id=property_id,
                        agreement_id=agreement_id,
                        party_id=person["id"],
                        channel=channel,
                        purpose="account",
                        body=body,
                        subject=subject if channel == "email" else None,
                    )
            except SendRefused:
                result = None
            if result is not None and result.status in ("sent", "logged", "delivered"):
                break
        if result is not None and result.status in ("sent", "logged", "delivered"):
            told += 1
        else:
            not_told += 1
    return Told(told, not_told)


# Packages ------------------------------------------------------------------------------------


def log_package(
    s: Session,
    sender: Sender,
    property_id: uuid.UUID,
    *,
    agreement_id,
    carrier: str,
    held_at: str,
    now: datetime,
    tracking: str | None = None,
    description: str | None = None,
    perishable: bool = False,
    notify: bool = True,
) -> tuple[uuid.UUID, Told | None]:
    """Log a package and, unless the desk says not to, tell the household now."""
    conn = s.connection()
    aid = _household(conn, property_id, agreement_id)
    if carrier not in CARRIER_WORDS:
        raise DeskRefused("Please choose the carrier.")
    held = _clean(held_at, 80)
    if not held:
        raise DeskRefused("Please say where the package is held.")
    pid = _q(
        conn,
        "INSERT INTO frontdesk.package (property_id, agreement_id, carrier, tracking, "
        "description, held_at, perishable) VALUES (:p, :a, :c, :t, :d, :h, :x) RETURNING id",
        p=property_id,
        a=aid,
        c=carrier,
        t=_clean(tracking, 60),
        d=_clean(description, 200),
        h=held,
        x=bool(perishable),
    ).scalar_one()
    told = notify_package(s, sender, property_id, pid, now) if notify else None
    return pid, told


def notify_package(s: Session, sender: Sender, property_id, package_id, now: datetime) -> Told:
    """Tell the household a package is waiting (D16 Register: "A package arrived for you.
    Would you like us to bring it up?"). Recorded once."""
    conn = s.connection()
    pkg = _package(conn, property_id, package_id)
    if pkg["notified_at"] is not None:
        raise DeskRefused("The household was already told about this package.")
    where = pkg["held_at"]
    extra = " It needs the refrigerator, so please collect it soon." if pkg["perishable"] else ""

    def body(name: str) -> str:
        return (
            f"{_greeting(now)}, {name}. A package arrived for you"
            f"{' from ' + CARRIER_WORDS[pkg['carrier']] if pkg['carrier'] != 'other' else ''}."
            f" It is waiting at {where}.{extra} Would you like us to bring it to your home? "
            "Reply here or tap Packages in your portal."
        )

    told = _tell(
        s, sender, property_id=property_id, agreement_id=pkg["agreement_id"], body_for=body,
        subject="A package arrived for you",
    )  # fmt: skip
    _q(
        conn,
        "UPDATE frontdesk.package SET notified_at = clock_timestamp() WHERE id = :id",
        id=package_id,
    )
    return told


def follow_up(s: Session, sender: Sender, property_id, package_id, now: datetime) -> Told:
    """The 48-hour follow-up for a package still waiting. Sent once."""
    conn = s.connection()
    pkg = _package(conn, property_id, package_id)
    if pkg["outcome"] is not None:
        raise DeskRefused("This package has already left the desk.")
    if pkg["followed_up_at"] is not None:
        raise DeskRefused("This package was already followed up.")

    def body(name: str) -> str:
        return (
            f"{_greeting(now)}, {name}. Your package is still waiting for you at "
            f"{pkg['held_at']}. We are glad to bring it to your home; just reply with a good "
            "time."
        )

    told = _tell(
        s, sender, property_id=property_id, agreement_id=pkg["agreement_id"], body_for=body,
        subject="Your package is waiting",
    )  # fmt: skip
    _q(
        conn,
        "UPDATE frontdesk.package SET followed_up_at = clock_timestamp() WHERE id = :id",
        id=package_id,
    )
    return told


def close_package(conn, property_id, package_id, *, outcome: str, handed_to: str | None):
    if outcome not in OUTCOME_WORDS:
        raise DeskRefused("Please say how the package left the desk.")
    pkg = _package(conn, property_id, package_id)
    if pkg["outcome"] is not None:
        raise DeskRefused("This package has already left the desk.")
    who = _clean(handed_to, 120)
    if outcome == "picked_up" and not who:
        raise DeskRefused("Please write the name of the person who collected it.")
    _q(
        conn,
        "UPDATE frontdesk.package SET outcome = :o, handed_to = :w, "
        "closed_at = clock_timestamp(), closed_by = governance.current_actor() WHERE id = :id",
        o=outcome,
        w=who,
        id=package_id,
    )


def _package(conn, property_id, package_id) -> dict:
    row = (
        _q(
            conn,
            "SELECT * FROM frontdesk.package WHERE id = :id AND property_id = :p",
            id=package_id,
            p=property_id,
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DeskRefused("That package is not on this property's record.")
    return dict(row)


PACKAGES_SQL = """
SELECT k.*, (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
              ON sp.id = s.space_id WHERE s.agreement_id = k.agreement_id
              ORDER BY sp.code LIMIT 1) AS site,
       coalesce((SELECT string_agg(p.family_name, ' & ' ORDER BY p.family_name)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = k.agreement_id AND ap.role = 'lessee'), '') AS names
  FROM frontdesk.package k
 WHERE k.property_id = :p AND {where}
 ORDER BY {order}
"""


def waiting(conn, property_id, now: datetime) -> list[dict]:
    """Packages still at the desk, oldest first, with what each is owed."""
    rows = [
        dict(r)
        for r in _q(
            conn,
            PACKAGES_SQL.format(where="k.outcome IS NULL", order="k.received_at"),
            p=property_id,
        ).mappings()
    ]
    for r in rows:
        age = now - r["received_at"]
        r["age"] = age
        r["notify_late"] = r["notified_at"] is None and age > NOTIFY_WITHIN
        r["notified_late"] = (
            r["notified_at"] is not None and r["notified_at"] - r["received_at"] > NOTIFY_WITHIN
        )
        r["follow_up_due"] = r["followed_up_at"] is None and age >= FOLLOW_UP_AFTER
    return rows


def recent(conn, property_id, now: datetime, days: int = 14) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            PACKAGES_SQL.format(
                where="k.outcome IS NOT NULL AND k.closed_at >= :since",
                order="k.closed_at DESC",
            ),
            p=property_id,
            since=now - timedelta(days=days),
        ).mappings()
    ]


def figures(conn, property_id, now: datetime) -> dict:
    w = waiting(conn, property_id, now)
    r = (
        _q(
            conn,
            "SELECT count(*) FILTER (WHERE received_at >= :day) AS today, "
            "count(*) FILTER (WHERE notified_at IS NOT NULL AND received_at >= :month) AS told, "
            "count(*) FILTER (WHERE notified_at IS NOT NULL AND received_at >= :month AND "
            "notified_at - received_at <= interval '30 minutes') AS told_on_time "
            "FROM frontdesk.package WHERE property_id = :p",
            p=property_id,
            day=now.replace(hour=0, minute=0, second=0, microsecond=0),
            month=now - timedelta(days=30),
        )
        .mappings()
        .one()
    )
    return {
        "waiting": len(w),
        "notify_late": sum(1 for x in w if x["notify_late"]),
        "follow_up_due": sum(1 for x in w if x["follow_up_due"]),
        "door": sum(1 for x in w if x["delivery_requested_at"] is not None),
        "today": r["today"],
        "told": r["told"],
        "on_time": r["told_on_time"],
    }


# Guest passes and visits -------------------------------------------------------------------


def _code(conn, property_id) -> str:
    for _ in range(20):
        c = f"{secrets.randbelow(1_000_000):06d}"
        if not _q(
            conn,
            "SELECT 1 FROM frontdesk.guest_pass WHERE property_id = :p AND code = :c",
            p=property_id,
            c=c,
        ).scalar():
            return c
    raise DeskRefused("No pass code was free. Please try again.")


def register_pass(
    conn,
    property_id: uuid.UUID,
    *,
    agreement_id,
    guest_name: str,
    kind: str,
    starts_on: date,
    ends_on: date,
    today: date,
    weekdays: list[int] | None = None,
    vehicle: str | None = None,
    note: str | None = None,
    by_party: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str]:
    aid = _household(conn, property_id, agreement_id) if by_party is None else agreement_id
    name = _clean(guest_name, 120)
    if not name:
        raise DeskRefused("Please give the guest's name.")
    if kind not in KIND_WORDS:
        raise DeskRefused("Please say who the guest is.")
    if starts_on < today:
        raise DeskRefused("A pass cannot start in the past.")
    if ends_on < starts_on:
        raise DeskRefused("The last day must be on or after the first.")
    if (ends_on - starts_on).days > LONGEST_PASS_DAYS:
        raise DeskRefused("A pass can run for a year at most.")
    days = sorted({int(x) for x in weekdays or []}) or None
    if days and not set(days) <= {1, 2, 3, 4, 5, 6, 7}:
        raise DeskRefused("Please choose the days of the week.")
    if days and not any((starts_on + timedelta(n)).isoweekday() in days
                        for n in range(min(7, (ends_on - starts_on).days + 1))):  # fmt: skip
        raise DeskRefused("None of the chosen weekdays falls between those dates.")
    code = _code(conn, property_id)
    pid = _q(
        conn,
        "INSERT INTO frontdesk.guest_pass (property_id, agreement_id, guest_name, kind, "
        "vehicle, note, starts_on, ends_on, weekdays, code, registered_by_party) VALUES "
        "(:p, :a, :n, :k, :v, :note, :s, :e, CAST(:w AS smallint[]), :c, :by) RETURNING id",
        p=property_id,
        a=aid,
        n=name,
        k=kind,
        v=_clean(vehicle, 60),
        note=_clean(note, 300),
        s=starts_on,
        e=ends_on,
        w=days,
        c=code,
        by=by_party,
    ).scalar_one()
    return pid, code


def withdraw_pass(conn, pass_id: uuid.UUID) -> None:
    done = _q(
        conn,
        "UPDATE frontdesk.guest_pass SET withdrawn_at = clock_timestamp(), "
        "withdrawn_by = governance.current_actor() WHERE id = :id AND withdrawn_at IS NULL "
        "RETURNING id",
        id=pass_id,
    ).scalar()
    if not done:
        raise DeskRefused("That pass is not open.")


def pass_valid_on(p: dict, day: date) -> bool:
    if p["withdrawn_at"] is not None or not p["starts_on"] <= day <= p["ends_on"]:
        return False
    return not p["weekdays"] or day.isoweekday() in p["weekdays"]


PASSES_SQL = """
SELECT g.*, (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
              ON sp.id = s.space_id WHERE s.agreement_id = g.agreement_id
              ORDER BY sp.code LIMIT 1) AS site
  FROM frontdesk.guest_pass g
 WHERE {where}
 ORDER BY g.starts_on, g.guest_name
"""


def expected(conn, property_id, today: date) -> list[dict]:
    """Passes good today, for the desk."""
    rows = _q(
        conn,
        PASSES_SQL.format(
            where="g.property_id = :p AND g.withdrawn_at IS NULL AND g.starts_on <= :d "
            "AND g.ends_on >= :d"
        ),
        p=property_id,
        d=today,
    ).mappings()
    return [dict(r) for r in rows if pass_valid_on(dict(r), today)]


def household_passes(conn, agreement_id, today: date) -> list[dict]:
    rows = _q(
        conn,
        PASSES_SQL.format(where="g.agreement_id = :a AND g.ends_on >= :d"),
        a=agreement_id,
        d=today,
    ).mappings()
    return [dict(r) for r in rows]


def find_pass(conn, property_id, code: str, today: date) -> dict:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != 6:
        raise DeskRefused("A pass code has six digits.")
    row = (
        _q(
            conn,
            PASSES_SQL.format(where="g.property_id = :p AND g.code = :c"),
            p=property_id,
            c=code,
        )  # fmt: skip
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DeskRefused("No pass has that code.")
    row = dict(row)
    if row["withdrawn_at"] is not None:
        raise DeskRefused(f"The pass for {row['guest_name']} was withdrawn.")
    if not pass_valid_on(row, today):
        raise DeskRefused(f"The pass for {row['guest_name']} is not good today.")
    return row


def check_in(
    s: Session,
    sender: Sender,
    property_id: uuid.UUID,
    *,
    now: datetime,
    today: date,
    code: str | None = None,
    agreement_id=None,
    guest_name: str | None = None,
    kind: str = "guest",
    announce: bool = True,
) -> tuple[uuid.UUID, Told | None]:
    """A guest arrives: by pass code, or as a walk-up for a household. The household is told
    and the arrival goes on the shift log."""
    conn = s.connection()
    if code:
        p = find_pass(conn, property_id, code, today)
        aid, name, kind, pass_id = p["agreement_id"], p["guest_name"], p["kind"], p["id"]
    else:
        aid = _household(conn, property_id, agreement_id)
        name = _clean(guest_name, 120)
        if not name:
            raise DeskRefused("Please give the guest's name.")
        if kind not in KIND_WORDS:
            raise DeskRefused("Please say who the guest is.")
        pass_id = None
    vid = _q(
        conn,
        "INSERT INTO frontdesk.visit (property_id, agreement_id, pass_id, guest_name, kind) "
        "VALUES (:p, :a, :g, :n, :k) RETURNING id",
        p=property_id,
        a=aid,
        g=pass_id,
        n=name,
        k=kind,
    ).scalar_one()
    told = None
    if announce:
        told = _tell(
            s, sender, property_id=property_id, agreement_id=aid,
            body_for=lambda _n: f"{name} is here to see you.", subject=f"{name} is here",
        )  # fmt: skip
        _q(
            conn,
            "UPDATE frontdesk.visit SET announced_at = clock_timestamp() WHERE id = :id",
            id=vid,
        )
    site = _q(
        conn,
        "SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp "
        "ON sp.id = s.space_id WHERE s.agreement_id = :a ORDER BY sp.code LIMIT 1",
        a=aid,
    ).scalar()
    how = "with a pass" if pass_id else "without a pass"
    add_entry(
        conn, property_id, kind="visitor", visit_id=vid,
        body=f"{name} ({KIND_WORDS[kind].lower()}) arrived for home site {site or '-'}, {how}.",
    )  # fmt: skip
    return vid, told


def check_out(conn, property_id, visit_id) -> None:
    done = _q(
        conn,
        "UPDATE frontdesk.visit SET left_at = clock_timestamp() WHERE id = :id "
        "AND property_id = :p AND left_at IS NULL RETURNING id",
        id=visit_id,
        p=property_id,
    ).scalar()
    if not done:
        raise DeskRefused("That visit is already closed.")


VISITS_SQL = """
SELECT v.*, (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
              ON sp.id = s.space_id WHERE s.agreement_id = v.agreement_id
              ORDER BY sp.code LIMIT 1) AS site
  FROM frontdesk.visit v
 WHERE {where}
 ORDER BY v.arrived_at DESC
 LIMIT 200
"""


def on_site(conn, property_id) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            VISITS_SQL.format(
                where="v.property_id = :p AND v.left_at IS NULL "
                "AND v.arrived_at > now() - interval '1 day'"
            ),  # fmt: skip
            p=property_id,
        ).mappings()
    ]


def household_visits(conn, agreement_id, days: int = 30) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            VISITS_SQL.format(
                where="v.agreement_id = :a AND v.arrived_at > now() - make_interval(days => :d)"
            ),  # fmt: skip
            a=agreement_id,
            d=days,
        ).mappings()
    ]


# The shift log -----------------------------------------------------------------------------


def add_entry(conn, property_id, *, kind: str, body: str, visit_id=None) -> uuid.UUID:
    if kind not in ENTRY_WORDS:
        raise DeskRefused("Please choose what kind of entry this is.")
    words = (body or "").strip()
    if not words:
        raise DeskRefused("Please write the entry.")
    return _q(
        conn,
        "INSERT INTO frontdesk.shift_entry (property_id, kind, body, visit_id) "
        "VALUES (:p, :k, :b, :v) RETURNING id",
        p=property_id,
        k=kind,
        b=words[:2000],
        v=visit_id,
    ).scalar_one()


def entries(conn, property_id, now: datetime, days: int = LOG_DAYS) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM frontdesk.shift_entry WHERE property_id = :p AND entered_at >= :s "
            "ORDER BY entered_at DESC LIMIT 300",
            p=property_id,
            s=now - timedelta(days=days),
        ).mappings()
    ]


# The resident's side -----------------------------------------------------------------------


def my_packages(conn, agreement_id, now: datetime) -> dict:
    rows = [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM frontdesk.package WHERE agreement_id = :a AND (outcome IS NULL "
            "OR closed_at >= :since) ORDER BY outcome IS NOT NULL, received_at DESC",
            a=agreement_id,
            since=now - timedelta(days=30),
        ).mappings()
    ]
    return {
        "waiting": [r for r in rows if r["outcome"] is None],
        "recent": [r for r in rows if r["outcome"] is not None],
    }


def ask_delivery(conn, package_id: uuid.UUID) -> None:
    ok = _q(conn, "SELECT frontdesk.ask_delivery(:id)", id=package_id).scalar()
    if not ok:
        raise DeskRefused("That package is not waiting for you, or you already asked.")


REACH_SQL = """
SELECT ap.agreement_id,
       (SELECT cp.value FROM identity.contact_point cp WHERE cp.party_id = ap.party_id
           AND cp.channel IN ('voice', 'sms') AND cp.retired_at IS NULL
         ORDER BY cp.channel = 'voice' DESC, cp.created_at DESC LIMIT 1) AS phone,
       (SELECT cp.value FROM identity.contact_point cp WHERE cp.party_id = ap.party_id
           AND cp.channel = 'sms' AND cp.retired_at IS NULL
         ORDER BY cp.created_at DESC LIMIT 1) AS mobile,
       (SELECT cp.value FROM identity.contact_point cp WHERE cp.party_id = ap.party_id
           AND cp.channel = 'email' AND cp.retired_at IS NULL
         ORDER BY cp.created_at DESC LIMIT 1) AS email
  FROM agreement.agreement_party ap
 WHERE ap.agreement_id = ANY(:ids) AND ap.role = 'lessee'
   AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date)
 ORDER BY ap.agreement_id, ap.party_id
"""


def reach(conn, agreement_ids) -> dict:
    """Call, Text and Email for each household: the first person on the lease with each."""
    out: dict = {}
    ids = list({a for a in agreement_ids if a})
    if not ids:
        return out
    for r in _q(conn, REACH_SQL, ids=ids).mappings():
        cur = out.setdefault(r["agreement_id"], {"phone": None, "mobile": None, "email": None})
        for k in ("phone", "mobile", "email"):
            cur[k] = cur[k] or r[k]
    return out
