"""Writing, routing and reading notifications (decision 0079).

`emit` is the one way a notification comes into being. It writes the in-app row for each
recipient in their language, decides the outside channels from the person's preferences
and the kind's defaults, applies the schedule (quiet hours, pause, daily summary) and hands
immediate deliveries to the senders. Everything else here reads the inbox, moves its three
states, and keeps the person's settings.

The rules, in order (specification §7):

1. The row is written in the recipient's chosen language with the catalog's text.
2. A resident-facing body passes the fair housing floor; a held body stops the emit.
3. In-app always. Outside channels follow the preference for the category, then the
   catalog default for the door.
4. Urgent breaks through quiet hours, the pause and the summary.
5. Quiet hours and the pause hold text and push until they end; email goes.
6. A summary hour bundles normal and quiet email into one message at that hour.
7. Email and text go through comms.service.send, so consent, STOP and the record hold.
8. Push goes through upp.notify.webpush; without keys it is logged.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import Refused as SendRefused
from upp.comms.service import send
from upp.locale import catalog as words
from upp.locale import preference as language_choice
from upp.notify import webpush
from upp.notify.catalog import BY_KEY, CHANNELS, LOCKED_CATEGORIES, SWITCHABLE, Kind, defaults

INBOX_DAYS = 90  # rows older than this leave the inbox unless saved; the record keeps them
RESIDENT_QUIET = (time(21, 0), time(8, 0))  # the resident default, held for the owner's veto


class NotifyRefused(Exception):
    """The notification cannot be written as asked, in the team's words."""


@dataclass
class Recipient:
    party_id: uuid.UUID
    door: str  # team, resident or vendor: which defaults apply
    name: str = ""  # the given name the text addresses; looked up when empty


@dataclass
class Outcome:
    notification_ids: list[uuid.UUID] = field(default_factory=list)
    deliveries: list[tuple[str, str]] = field(default_factory=list)  # (channel, status)


# Settings and preferences ---------------------------------------------------------------------


def setting(s: Session, party_id: uuid.UUID) -> dict:
    row = s.execute(
        text("SELECT * FROM notify.setting WHERE party_id = :p"), {"p": party_id}
    ).mappings().one_or_none()  # fmt: skip
    if row:
        return dict(row)
    return {
        "party_id": party_id,
        "quiet_start": None,
        "quiet_end": None,
        "quiet_days": [0, 1, 2, 3, 4, 5, 6],
        "summary_hour": None,
        "paused_until": None,
        "unset": True,
    }


def save_setting(
    s: Session,
    party_id: uuid.UUID,
    *,
    quiet_start: str | None,
    quiet_end: str | None,
    quiet_days: list[int] | None,
    summary_hour: int | None,
    paused_until: datetime | None,
) -> None:
    start = _time(quiet_start)
    end = _time(quiet_end)
    if (start is None) != (end is None):
        raise NotifyRefused("Quiet hours need both a start and an end.")
    if start is not None and start == end:
        raise NotifyRefused("Quiet hours need to end at a different time than they start.")
    days = sorted({int(x) for x in (quiet_days or [])} & set(range(7)))
    if start is not None and not days:
        raise NotifyRefused("Choose at least one day for quiet hours.")
    if summary_hour is not None and not 0 <= summary_hour <= 23:
        raise NotifyRefused("The summary hour is an hour of the day.")
    s.execute(
        text(
            "INSERT INTO notify.setting (party_id, quiet_start, quiet_end, quiet_days, "
            "summary_hour, paused_until) VALUES (:p, :qs, :qe, :qd, :sh, :pu) "
            "ON CONFLICT (party_id) DO UPDATE SET quiet_start = EXCLUDED.quiet_start, "
            "quiet_end = EXCLUDED.quiet_end, quiet_days = EXCLUDED.quiet_days, "
            "summary_hour = EXCLUDED.summary_hour, paused_until = EXCLUDED.paused_until, "
            "updated_at = clock_timestamp(), updated_by = governance.current_actor()"
        ),
        {
            "p": party_id,
            "qs": start,
            "qe": end,
            "qd": days or [0, 1, 2, 3, 4, 5, 6],
            "sh": summary_hour,
            "pu": paused_until,
        },
    )


def _time(raw: str | None) -> time | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return time.fromisoformat(raw)
    except ValueError:
        raise NotifyRefused("A time looks like 21:00.") from None


def preferences(s: Session, party_id: uuid.UUID) -> dict[tuple[str, str], bool]:
    """{(category, channel): allowed} for every switchable category, from the latest row."""
    rows = s.execute(
        text(
            "SELECT DISTINCT ON (category, channel) category, channel, allowed "
            "FROM notify.preference WHERE party_id = :p "
            "ORDER BY category, channel, recorded_at DESC, id DESC"
        ),
        {"p": party_id},
    ).all()
    return {(r.category, r.channel): r.allowed for r in rows}


def set_preference(
    s: Session, party_id: uuid.UUID, category: str, channel: str, allowed: bool
) -> None:
    if category not in SWITCHABLE or channel not in CHANNELS:
        raise NotifyRefused("That notification setting is not one we offer.")
    s.execute(
        text(
            "INSERT INTO notify.preference (party_id, category, channel, allowed) "
            "VALUES (:p, :c, :ch, :a)"
        ),
        {"p": party_id, "c": category, "ch": channel, "a": allowed},
    )


def save_preferences(s: Session, party_id: uuid.UUID, door: str, wanted: set[tuple[str, str]]):
    """Write only what changed against the grid in force, so the ledger stays short."""
    now = effective_grid(s, party_id, door)
    for key, on in now.items():
        want = key in wanted
        if want != on:
            set_preference(s, party_id, key[0], key[1], want)


def effective_grid(s: Session, party_id: uuid.UUID, door: str) -> dict[tuple[str, str], bool]:
    """Every switchable (category, channel) and whether it is on for this person: their own
    rows, else the catalog default for the door (on where any kind in the category takes
    the channel by default)."""
    chosen = preferences(s, party_id)
    out = {}
    for category in SWITCHABLE:
        for channel in CHANNELS:
            if (category, channel) in chosen:
                out[(category, channel)] = chosen[(category, channel)]
            else:
                out[(category, channel)] = any(
                    channel in defaults(k, door) for k in BY_KEY.values() if k.category == category
                )
    return out


# Writing ------------------------------------------------------------------------------------


def emit(
    s: Session,
    sender: Sender | None,
    *,
    kind: str,
    recipients: list[Recipient],
    property_id: uuid.UUID | None,
    subject: tuple[str, uuid.UUID] | None = None,
    href: str | None = None,
    now: datetime | None = None,
    in_app_only: bool = False,
    **fields,
) -> Outcome:
    """Write one notification per recipient and carry it out by their channels.

    `fields` fill the kind's text. `in_app_only` writes the row without any outside
    delivery, for events another system already carried out (the package text, a
    broadcast, the Digest), so nobody hears the same thing twice."""
    k = BY_KEY.get(kind)
    if k is None:
        raise NotifyRefused(f"No such notification kind: {kind}")
    now = now or datetime.now(UTC)
    tz = _property_zone(s, property_id)
    out = Outcome()
    seen: set[uuid.UUID] = set()
    for r in recipients:
        if r.party_id in seen:
            continue
        seen.add(r.party_id)
        lang = language_choice.chosen(s.connection(), r.party_id) or words.SOURCE_LANGUAGE
        name = r.name or _given_name(s, r.party_id)
        title = _fill(words.lookup(k.title, lang=lang), name, fields)
        body = _fill(words.lookup(k.body, lang=lang), name, fields)
        if r.door == "resident":
            _fair_housing(title, body)
        # The id is drawn first: a row written for someone else cannot be read back by the
        # writer under row-level security, so RETURNING would refuse it.
        nid = s.execute(text("SELECT governance.uuid_v7()")).scalar_one()
        s.execute(
            text(
                "INSERT INTO notify.notification (id, party_id, property_id, kind, category, "
                "priority, title, body, href, subject_kind, subject_id, language) VALUES "
                "(:id, :p, :prop, :k, :c, :pr, :t, :b, :h, :sk, :sid, :l)"
            ),
            {
                "id": nid,
                "p": r.party_id,
                "prop": property_id,
                "k": k.key,
                "c": k.category,
                "pr": k.priority,
                "t": title,
                "b": body,
                "h": href,
                "sk": subject[0] if subject else None,
                "sid": subject[1] if subject else None,
                "l": lang,
            },
        )
        out.notification_ids.append(nid)
        if in_app_only:
            continue
        for channel in _channels_for(s, k, r):
            status = _deliver(
                s, sender, nid, k, r, channel, title, body, property_id, tz, now, fields
            )
            out.deliveries.append((channel, status))
    return out


def _channels_for(s: Session, k: Kind, r: Recipient) -> list[str]:
    if k.category in LOCKED_CATEGORIES:
        return [c for c in CHANNELS if c in defaults(k, r.door)]
    grid = effective_grid(s, r.party_id, r.door)
    chosen = preferences(s, r.party_id)
    out = []
    for c in CHANNELS:
        key = (k.category, c)
        if key in chosen:
            if chosen[key]:
                out.append(c)
        elif c in defaults(k, r.door) and grid[key]:
            out.append(c)
    return out


def _deliver(s, sender, nid, k, r, channel, title, body, property_id, tz, now, fields) -> str:
    st = setting(s, r.party_id)
    held_until = None if k.priority == "urgent" else _held_until(st, r.door, tz, now)
    if channel in ("sms", "push") and held_until is not None:
        _delivery(s, nid, channel, "held", send_after=held_until, reason="Quiet hours")
        return "held"
    if channel == "email" and k.priority != "urgent" and st.get("summary_hour") is not None:
        _delivery(s, nid, channel, "bundled", reason="Waiting for the daily summary")
        return "bundled"
    if channel != "push" and not _can_carry(s, r.party_id):
        # A resident's session may record a message to the resident, and a team member's
        # to anyone at their properties; anything else waits for the delivery run.
        _delivery(s, nid, channel, "queued", reason="Waiting for the delivery run")
        return "queued"
    return carry(s, sender, nid, k, r.party_id, channel, title, body, property_id, fields)


def _can_carry(s: Session, party_id) -> bool:
    row = s.execute(
        text(
            "SELECT current_user AS who, governance.actor_party() = :p AS self, "
            "cardinality(governance.team_entities()) > 0 AS team"
        ),
        {"p": party_id},
    ).mappings().one()  # fmt: skip
    return row["who"] != "upp_app" or bool(row["self"]) or bool(row["team"])


def carry(s, sender, nid, k: Kind, party_id, channel, title, body, property_id, fields) -> str:
    """Carry one delivery out now and record what happened."""
    sender = sender or Sender()
    if channel == "push":
        status, reason, sub = webpush.send_to_party(s, party_id, title, body, k, fields)
        _delivery(s, nid, channel, status, reason=reason, subscription_id=sub)
        return status
    if property_id is None:
        _delivery(s, nid, channel, "skipped", reason="No property to send from")
        return "skipped"
    try:
        result = send(
            s,
            sender,
            property_id=property_id,
            agreement_id=fields.get("agreement_id"),
            party_id=party_id,
            channel=channel,
            purpose=k.purpose,
            body=body if channel == "sms" else body + _email_foot(fields),
            subject=title if channel == "email" else None,
        )
    except SendRefused as why:
        _delivery(s, nid, channel, "failed", reason=str(why))
        return "failed"
    status = {"logged": "logged", "sent": "sent", "delivered": "sent"}.get(
        result.status, result.status
    )
    _delivery(s, nid, channel, status, reason=result.reason, message_id=result.id)
    return status


def _delivery(s, nid, channel, status, *, reason=None, send_after=None, message_id=None,
              subscription_id=None):  # fmt: skip
    s.execute(
        text(
            "INSERT INTO notify.delivery (notification_id, channel, status, reason, "
            "send_after, message_id, subscription_id) VALUES (:n, :c, :s, :r, :a, :m, :sub)"
        ),
        {
            "n": nid,
            "c": channel,
            "s": status,
            "r": reason,
            "a": send_after,
            "m": message_id,
            "sub": subscription_id,
        },
    )


def _email_foot(fields: dict) -> str:
    link = fields.get("link")
    return f"\n\n{link}" if link else ""


def _held_until(st: dict, door: str, tz: ZoneInfo, now: datetime) -> datetime | None:
    """When quiet hours or a pause end, or None when nothing holds the message now."""
    paused = st.get("paused_until")
    if paused and paused > now:
        return paused
    start, end = st.get("quiet_start"), st.get("quiet_end")
    if start is None and st.get("unset") and door == "resident":
        start, end = RESIDENT_QUIET
    if start is None:
        return None
    local = now.astimezone(tz)
    days = set(st.get("quiet_days") or range(7))
    t = local.time()
    if start < end:  # the same day, 13:00 to 15:00
        inside = start <= t < end and local.weekday() in days
        ends = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    else:  # over midnight, 21:00 to 08:00: the evening belongs to its own day
        if t >= start:
            inside = local.weekday() in days
            ends = (local + timedelta(days=1)).replace(
                hour=end.hour, minute=end.minute, second=0, microsecond=0
            )
        else:
            inside = t < end and (local - timedelta(days=1)).weekday() in days
            ends = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    return ends.astimezone(UTC) if inside else None


def _property_zone(s: Session, property_id) -> ZoneInfo:
    if property_id is None:
        return ZoneInfo("UTC")
    tz = s.execute(
        text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"),
        {"p": property_id},
    ).scalar()
    return ZoneInfo(tz or "UTC")


def _given_name(s: Session, party_id) -> str:
    row = s.execute(
        text(
            "SELECT coalesce(preferred_name, given_name, organization_name, '') FROM "
            "identity.party WHERE id = :p"
        ),
        {"p": party_id},
    ).scalar()
    return row or ""


def _fill(template: str, name: str, fields: dict) -> str:
    class _Safe(dict):
        def __missing__(self, key):
            return ""

    values = _Safe({k: ("" if v is None else v) for k, v in fields.items()})
    values.setdefault("name", name)
    values["name"] = values.get("name") or name
    out = template.format_map(values)
    # A placeholder nobody filled leaves a double space or a stray comma; tidy both.
    return " ".join(out.replace(" ,", ",").split())


def _fair_housing(*texts: str) -> None:
    from upp.fairhousing.service import WordingHeld, floor

    try:
        floor(*texts)
    except WordingHeld as held:
        raise NotifyRefused(str(held)) from None


# Recipients ---------------------------------------------------------------------------------


def holders(s: Session, property_id, feature: str, right: str = "E") -> list[Recipient]:
    """Every team member who holds `right` on `feature` at the property now."""
    rows = s.execute(
        text("SELECT notify.holders(:p, :f, :r)"), {"p": property_id, "f": feature, "r": right}
    ).scalars()
    return [Recipient(pid, "team") for pid in rows]


def lessees(s: Session, agreement_id) -> list[Recipient]:
    rows = s.execute(
        text(
            "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
            "AND role = 'lessee' AND (upper_inf(valid) OR upper(valid) > current_date) "
            "ORDER BY id"
        ),
        {"a": agreement_id},
    ).scalars()
    return [Recipient(pid, "resident") for pid in rows]


def vendor_contacts(s: Session, vendor_id) -> list[Recipient]:
    rows = s.execute(
        text(
            "SELECT party_id FROM service.vendor_contact WHERE vendor_id = :v "
            "AND ended_at IS NULL ORDER BY party_id"
        ),
        {"v": vendor_id},
    ).scalars()
    return [Recipient(pid, "vendor") for pid in rows]


# Reading ------------------------------------------------------------------------------------


def inbox(s: Session, party_id, *, show: str = "unread", limit: int = 200) -> list[dict]:
    where = {
        "unread": "n.read_at IS NULL AND n.done_at IS NULL",
        "all": "n.done_at IS NULL",
        "saved": "n.saved_at IS NOT NULL",
        "done": "n.done_at IS NOT NULL",
    }.get(show, "n.read_at IS NULL AND n.done_at IS NULL")
    rows = s.execute(
        text(
            "SELECT n.*, coalesce(e.display_name, e.legal_name) AS property_name, "
            "(SELECT string_agg(d.channel || ':' || d.status, ' ' ORDER BY d.channel) "
            " FROM notify.delivery d WHERE d.notification_id = n.id) AS carried "
            f"FROM notify.notification n LEFT JOIN entity.entity e ON e.id = n.property_id "
            f"WHERE n.party_id = :p AND ({where}) "
            "AND (n.saved_at IS NOT NULL OR n.created_at >= clock_timestamp() - "
            "make_interval(days => :days)) "
            "ORDER BY n.created_at DESC LIMIT :n"
        ),
        {"p": party_id, "n": limit, "days": INBOX_DAYS},
    ).mappings()
    return [dict(r) for r in rows]


def counts(s: Session, party_id) -> dict:
    row = s.execute(
        text(
            "SELECT count(*) FILTER (WHERE read_at IS NULL AND done_at IS NULL) AS unread, "
            "count(*) FILTER (WHERE done_at IS NULL) AS open, "
            "count(*) FILTER (WHERE saved_at IS NOT NULL) AS saved, "
            "count(*) FILTER (WHERE done_at IS NOT NULL) AS done "
            "FROM notify.notification WHERE party_id = :p AND (saved_at IS NOT NULL OR "
            "created_at >= clock_timestamp() - make_interval(days => :days))"
        ),
        {"p": party_id, "days": INBOX_DAYS},
    ).mappings().one()  # fmt: skip
    return dict(row)


def unread_count(s: Session) -> int:
    return int(s.execute(text("SELECT notify.unread_count()")).scalar() or 0)


def mark(s: Session, party_id, notification_id, state: str, on: bool = True) -> bool:
    """Move read, done or saved for one of the person's own rows."""
    col = {"read": "read_at", "done": "done_at", "saved": "saved_at"}.get(state)
    if col is None:
        raise NotifyRefused("That is not a state a notification takes.")
    extra = ", read_at = coalesce(read_at, clock_timestamp())" if state == "done" and on else ""
    value = "clock_timestamp()" if on else "NULL"
    n = s.execute(
        text(
            f"UPDATE notify.notification SET {col} = {value}{extra} WHERE id = :i AND party_id = :p"
        ),
        {"i": notification_id, "p": party_id},
    ).rowcount
    return n == 1


def mark_all_read(s: Session, party_id) -> int:
    return s.execute(
        text(
            "UPDATE notify.notification SET read_at = clock_timestamp() "
            "WHERE party_id = :p AND read_at IS NULL AND done_at IS NULL"
        ),
        {"p": party_id},
    ).rowcount


def log(s: Session, property_ids: list, *, limit: int = 300) -> list[dict]:
    """The delivery log a team member with comms.notifications View reads: who was told
    what, by which channel, and what happened."""
    rows = s.execute(
        text(
            "SELECT n.id, n.kind, n.category, n.priority, n.title, n.created_at, n.read_at, "
            "n.language, concat_ws(' ', p.given_name, p.family_name) AS person, "
            "coalesce(e.display_name, e.legal_name) AS property_name, "
            "(SELECT string_agg(d.channel || ':' || d.status, ' ' ORDER BY d.channel) "
            " FROM notify.delivery d WHERE d.notification_id = n.id) AS carried "
            "FROM notify.notification n JOIN identity.party p ON p.id = n.party_id "
            "LEFT JOIN entity.entity e ON e.id = n.property_id "
            "WHERE n.property_id = ANY(:props) ORDER BY n.created_at DESC LIMIT :n"
        ),
        {"props": property_ids, "n": limit},
    ).mappings()
    return [dict(r) for r in rows]


def log_counts(s: Session, property_ids: list) -> dict:
    row = s.execute(
        text(
            "SELECT count(DISTINCT n.id) AS notifications, "
            "count(d.id) FILTER (WHERE d.status = 'sent') AS sent, "
            "count(d.id) FILTER (WHERE d.status = 'logged') AS logged, "
            "count(d.id) FILTER (WHERE d.status IN ('held', 'bundled', 'queued')) AS waiting, "
            "count(d.id) FILTER (WHERE d.status IN ('suppressed', 'failed', 'skipped')) "
            "AS not_sent, "
            "count(DISTINCT n.id) FILTER (WHERE n.read_at IS NOT NULL) AS read "
            "FROM notify.notification n LEFT JOIN notify.delivery d ON d.notification_id = n.id "
            "WHERE n.property_id = ANY(:props) "
            "AND n.created_at >= clock_timestamp() - interval '30 days'"
        ),
        {"props": property_ids},
    ).mappings().one()  # fmt: skip
    return dict(row)


def door_kind(s: Session, party_id, is_team: bool) -> str:
    """Which door's defaults a person takes: team, resident (a lessee on an agreement) or
    vendor (a contact of a vendor), resident when neither record exists."""
    if is_team:
        return "team"
    if s.execute(
        text(
            "SELECT 1 FROM agreement.agreement_party WHERE party_id = :p AND role = 'lessee' "
            "LIMIT 1"
        ),
        {"p": party_id},
    ).scalar():
        return "resident"
    if s.execute(
        text(
            "SELECT 1 FROM service.vendor_contact WHERE party_id = :p AND ended_at IS NULL LIMIT 1"
        ),
        {"p": party_id},
    ).scalar():
        return "vendor"
    return "resident"
