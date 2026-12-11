"""The Daily Resident Digest (decision 0047).

D04 v92 §05A: every evening the General Manager writes the next day's Digest for the
community: move-ins and move-outs by household salutation only, maintenance in shared
spaces, community events, weather or seasonal notes, building announcements, and one local
partner. It is never template-assembled, so the platform shows tomorrow's facts beside the
editor as prompts and never writes an entry itself. It never skips: the console shows the
days a Digest did not go out.

Each resident chooses daily, weekly (the Sunday evening edition) or none, the categories
they leave out, and email, text or both. Messages go through the platform's messaging
(decision 0032) for the community purpose, so each person's opt-outs also hold.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import LONGEST_TEXT, send
from upp.comms.service import Refused as SendRefused
from upp.fairhousing import service as fh

CATEGORIES = (
    ("move_in", "Move-Ins"),
    ("move_out", "Move-Outs"),
    ("maintenance", "Maintenance in Shared Spaces"),
    ("event", "Community Events"),
    ("weather", "Weather and Season"),
    ("announcement", "Building Announcements"),
    ("partner", "Neighborhood Partner"),
)
CATEGORY_WORDS = dict(CATEGORIES)
FREQUENCIES = (("daily", "Every evening"), ("weekly", "Sunday evenings only"),
               ("off", "Not at all"))  # fmt: skip
CHANNELS = (("email", "Email"), ("sms", "Text"), ("both", "Email and text"))
WEEKLY_DAY = 1  # the weekly edition is the one for Monday, sent Sunday evening
MISSED_WINDOW = 30


class DigestRefused(ValueError):
    """Something the Digest will not record, in the team's words."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def edition(conn, property_id, day: date, *, create: bool = False) -> dict | None:
    row = (
        _q(
            conn,
            "SELECT * FROM digest.edition WHERE property_id = :p AND for_day = :d",
            p=property_id,
            d=day,
        )  # fmt: skip
        .mappings()
        .one_or_none()
    )
    if row is None and create:
        _q(
            conn,
            "INSERT INTO digest.edition (property_id, for_day) VALUES (:p, :d) "
            "ON CONFLICT DO NOTHING",
            p=property_id,
            d=day,
        )
        return edition(conn, property_id, day)
    return dict(row) if row else None


def items(conn, edition_id) -> list[dict]:
    order = {k: i for i, (k, _) in enumerate(CATEGORIES)}
    rows = [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM digest.item WHERE edition_id = :e ORDER BY added_at",
            e=edition_id,
        ).mappings()
    ]
    rows.sort(key=lambda r: order[r["category"]])
    return rows


def add_item(conn, property_id, day: date, *, category: str, body: str, today: date):
    if category not in CATEGORY_WORDS:
        raise DigestRefused("Please choose the kind of entry.")
    words = (body or "").strip()
    if not words:
        raise DigestRefused("Please write the entry.")
    if len(words) > 600:
        raise DigestRefused("An entry can be at most 600 characters.")
    if day <= today - timedelta(days=1):
        raise DigestRefused("That day has passed.")
    try:
        fh.guard(conn, property_id, "digest", words, today=today)
    except fh.WordingHeld as held:
        raise DigestRefused(str(held)) from None
    e = edition(conn, property_id, day, create=True)
    if e["published_at"] is not None:
        raise DigestRefused("This Digest has gone out and is not changed.")
    return _q(
        conn,
        "INSERT INTO digest.item (edition_id, category, body) VALUES (:e, :c, :b) RETURNING id",
        e=e["id"],
        c=category,
        b=words,
    ).scalar_one()


def remove_item(conn, property_id, item_id) -> None:
    row = _q(
        conn,
        "SELECT e.published_at FROM digest.item i JOIN digest.edition e ON e.id = i.edition_id "
        "WHERE i.id = :i AND e.property_id = :p",
        i=item_id,
        p=property_id,
    ).one_or_none()
    if row is None:
        raise DigestRefused("That entry was not found.")
    if row.published_at is not None:
        raise DigestRefused("This Digest has gone out and is not changed.")
    _q(conn, "DELETE FROM digest.item WHERE id = :i", i=item_id)


# Tomorrow's facts, shown beside the editor as prompts ---------------------------------------


def facts(conn, property_id, day: date) -> dict:
    """What the record knows about the day, for the writer to use in their own words.
    Households appear by salutation only (D04 §05A); home site numbers never do."""

    def households(where: str) -> list[str]:
        rows = _q(
            conn,
            "SELECT DISTINCT a.id, (SELECT string_agg(DISTINCT p.family_name, ' and ') FROM "
            "agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id WHERE "
            "ap.agreement_id = a.id AND ap.role = 'lessee') AS fam FROM agreement.agreement a "
            "JOIN agreement.term_version v ON v.agreement_id = a.id AND v.version = (SELECT "
            "max(version) FROM agreement.term_version WHERE agreement_id = a.id) "
            f"WHERE a.property_id = :p AND a.status <> 'cancelled' AND {where}",
            p=property_id,
            d=day,
        ).all()
        return sorted(f"The {r.fam} household" for r in rows if r.fam)

    planned = _q(
        conn,
        "SELECT count(*) FROM service.service_issue WHERE property_id = :p AND status IN "
        "('open', 'responded') AND category IN ('routine_maintenance', "
        "'emergency_maintenance')",
        p=property_id,
    ).scalar()
    return {
        "move_ins": households("lower(v.term) = :d"),
        "move_outs": households("upper(v.term) = :d + 1 AND NOT upper_inf(v.term)"),
        "open_maintenance": planned,
        "weekday": day.strftime("%A"),
    }


# Publishing and sending ----------------------------------------------------------------------


def _community(conn, property_id) -> str:
    return _q(
        conn,
        "SELECT coalesce(display_name, legal_name) FROM entity.entity WHERE id = :p",
        p=property_id,
    ).scalar_one()


def compose(community: str, day: date, entries: list[dict], *, skip=()) -> str | None:
    kept = [e for e in entries if e["category"] not in skip]
    if not kept:
        return None
    lines = [f"Tomorrow at {community}, {day.strftime('%A, %B')} {day.day}."]
    current = None
    for e in kept:
        if e["category"] != current:
            current = e["category"]
            lines += ["", CATEGORY_WORDS[current]]
        lines.append(e["body"])
    lines += ["", "To change how often you receive this, open Account in your portal."]
    return "\n".join(lines)


def recipients(conn, property_id) -> list[dict]:
    """Every adult on a current lease here, with their Digest choices (defaults: every
    evening, by email, every category)."""
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT DISTINCT ON (ap.party_id) ap.party_id, a.id AS agreement_id, "
            "coalesce(dp.frequency, 'daily') AS frequency, coalesce(dp.skip_categories, "
            "'{}') AS skip, coalesce(dp.channel, 'email') AS channel "
            "FROM agreement.agreement a JOIN agreement.agreement_party ap ON ap.agreement_id "
            "= a.id AND ap.role = 'lessee' AND (upper_inf(ap.valid) OR upper(ap.valid) > "
            "current_date) LEFT JOIN digest.preference dp ON dp.party_id = ap.party_id AND "
            "dp.property_id = a.property_id WHERE a.property_id = :p AND a.status IN "
            "('active', 'notice_given', 'pending_signature') ORDER BY ap.party_id, a.id",
            p=property_id,
        ).mappings()
    ]


def publish_and_send(s: Session, sender: Sender, property_id, day: date, now: datetime) -> dict:
    """Publish the day's Digest and send it to everyone who wants it. Once only."""
    conn = s.connection()
    e = edition(conn, property_id, day)
    if e is None or not items(conn, e["id"]):
        raise DigestRefused("Write at least one entry first.")
    if e["published_at"] is not None:
        raise DigestRefused("This Digest has already gone out.")
    _q(
        conn,
        "UPDATE digest.edition SET send_at = :n, published_at = clock_timestamp(), "
        "published_by = governance.current_actor() WHERE id = :e",
        n=now,
        e=e["id"],
    )
    entries = items(conn, e["id"])
    community = _community(conn, property_id)
    counts = {"sent": 0, "skipped": 0, "not_reached": 0}
    told: list = []
    for r in recipients(conn, property_id):
        if r["frequency"] == "off" or (
            r["frequency"] == "weekly" and day.isoweekday() != WEEKLY_DAY
        ):
            counts["skipped"] += 1
            continue
        body = compose(community, day, entries, skip=set(r["skip"]))
        if body is None:
            counts["skipped"] += 1
            continue
        channels = ["email", "sms"] if r["channel"] == "both" else [r["channel"]]
        reached = False
        for ch in channels:
            text_body = body if ch == "email" else body[:LONGEST_TEXT]
            try:
                with s.begin_nested():
                    result = send(
                        s, sender, property_id=property_id, agreement_id=r["agreement_id"],
                        party_id=r["party_id"], channel=ch, purpose="community",
                        body=text_body,
                        subject=f"Tomorrow at {community}" if ch == "email" else None,
                    )  # fmt: skip
            except SendRefused:
                continue
            _q(
                conn,
                "INSERT INTO digest.delivery (edition_id, party_id, channel, message_id, "
                "status) VALUES (:e, :p, :c, :m, :s)",
                e=e["id"],
                p=r["party_id"],
                c=ch,
                m=result.id,
                s=result.status,
            )
            reached = reached or result.status in ("sent", "logged", "delivered")
        counts["sent" if reached else "not_reached"] += 1
        if reached:
            told.append(r["party_id"])
    _q(conn, "UPDATE digest.edition SET sent_at = clock_timestamp() WHERE id = :e", e=e["id"])
    if told:
        from upp.notify import events

        events.digest_sent(s, property_id, day, told)
    return counts


# What the console shows ----------------------------------------------------------------------


def history(conn, property_id, today: date, days: int = MISSED_WINDOW) -> list[dict]:
    """The last `days` days, newest first, each with its edition if one went out. The list
    stops at the first Digest, so days before it are neither shown nor counted as missed."""
    first = _q(
        conn,
        "SELECT min(for_day) FROM digest.edition WHERE property_id = :p AND sent_at IS NOT NULL",
        p=property_id,
    ).scalar()
    sent = {
        r.for_day: r
        for r in _q(
            conn,
            "SELECT e.for_day, e.sent_at, e.published_by, (SELECT count(*) FROM digest.item i "
            "WHERE i.edition_id = e.id) AS entries, (SELECT count(DISTINCT d.party_id) FROM "
            "digest.delivery d WHERE d.edition_id = e.id AND d.status IN ('sent', 'logged', "
            "'delivered')) AS reached FROM digest.edition e WHERE e.property_id = :p AND "
            "e.sent_at IS NOT NULL AND e.for_day > :since",
            p=property_id,
            since=today - timedelta(days=days),
        ).all()
    }
    out = []
    for n in range(days):
        d = today - timedelta(days=n)
        if first is None or d < first:
            break
        r = sent.get(d)
        out.append(
            {
                "day": d,
                "sent": r is not None,
                "missed": r is None and first is not None and first <= d < today,
                "entries": r.entries if r else 0,
                "reached": r.reached if r else 0,
                "by": r.published_by if r else None,
                "sent_at": r.sent_at if r else None,
            }
        )
    return out


def subscribers(conn, property_id) -> dict:
    rs = recipients(conn, property_id)
    return {
        "all": len(rs),
        "daily": sum(1 for r in rs if r["frequency"] == "daily"),
        "weekly": sum(1 for r in rs if r["frequency"] == "weekly"),
        "off": sum(1 for r in rs if r["frequency"] == "off"),
    }


# The resident's side -------------------------------------------------------------------------


def my_preference(conn, party_id, property_id) -> dict:
    row = (
        _q(
            conn,
            "SELECT * FROM digest.preference WHERE party_id = :me AND property_id = :p",
            me=party_id,
            p=property_id,
        )  # fmt: skip
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else {"frequency": "daily", "skip_categories": [], "channel": "email"}


def set_preference(conn, party_id, property_id, *, frequency, channel, keep: list[str]):
    if frequency not in dict(FREQUENCIES) or channel not in dict(CHANNELS):
        raise DigestRefused("Please choose how often and how.")
    skip = [k for k, _ in CATEGORIES if k not in set(keep)]
    _q(
        conn,
        "INSERT INTO digest.preference (party_id, property_id, frequency, skip_categories, "
        "channel) VALUES (:me, :p, :f, CAST(:s AS text[]), :c) ON CONFLICT (party_id, "
        "property_id) DO UPDATE SET frequency = EXCLUDED.frequency, skip_categories = "
        "EXCLUDED.skip_categories, channel = EXCLUDED.channel, updated_at = clock_timestamp()",
        me=party_id,
        p=property_id,
        f=frequency,
        s=skip,
        c=channel,
    )


def archive(conn, property_id, limit: int = 14) -> list[dict]:
    eds = [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM digest.edition WHERE property_id = :p AND sent_at IS NOT NULL "
            "ORDER BY for_day DESC LIMIT :n",
            p=property_id,
            n=limit,
        ).mappings()
    ]
    for e in eds:
        e["entries"] = items(conn, e["id"])
    return eds
