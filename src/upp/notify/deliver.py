"""Releasing what waits (decision 0078): held texts and push once quiet hours end, and the
daily summary email at each person's hour.

There is no job runner yet (E06), so `run_due` is run from the console (Notifications ›
Send What Is Due, feature comms.notifications Edit) and from `python -m upp.notify`, the
same rule the Daily Digest took (decision 0047). It runs as the ledger writer, which reads
every person's rows, and uses the same senders as the screens.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import Refused as SendRefused
from upp.comms.service import send
from upp.notify import service as ns
from upp.notify.catalog import BY_KEY


def run_due(
    engine: Engine, sender: Sender | None, now: datetime | None = None, *, token: str | None = None
) -> dict:
    """Release held deliveries whose time has come, carry what was queued, and send every
    summary that is due.

    With a team member's sign-in `token` (the console button) the run has their reach: email
    and text go to the people at their properties through the communications suite. Without
    one (the command line) it runs as the ledger writer, which carries push alone; email and
    text it cannot send are left queued for the delivery worker (E06)."""
    now = now or datetime.now(UTC)
    released = summaries = 0
    with Session(engine) as s:
        if token:
            s.execute(text("SET LOCAL ROLE upp_app"))
            s.execute(
                text(
                    "SELECT set_config('upp.session', :t, true), "
                    "set_config('upp.channel', 'browser', true)"
                ),
                {"t": token},
            )
        else:
            s.execute(text("SET LOCAL ROLE upp_ledger_writer"))
        s.execute(text("SELECT set_config('upp.actor', 'notify:run_due', true)"))
        released = _release_held(s, sender, now) + _carry_queued(s, sender)
        summaries = _send_summaries(s, sender, now)
        s.commit()
    return {"released": released, "summaries": summaries}


def _try_carry(s: Session, sender, row, channel: str) -> str:
    """Carry one row in a savepoint; a refusal this role cannot get past leaves it queued."""
    k = BY_KEY.get(row["kind"])
    if k is None:
        return "no_kind"
    try:
        with s.begin_nested():
            return ns.carry(
                s, sender, row["id"], k, row["party_id"], channel, row["title"], row["body"],
                row["property_id"], {},
            )  # fmt: skip
    except Exception:  # noqa: BLE001 - the row stays for the worker; nothing else is lost
        return "queued"


def _release_held(s: Session, sender, now: datetime) -> int:
    rows = s.execute(
        text(
            "SELECT d.id AS delivery_id, d.channel, n.* FROM notify.delivery d "
            "JOIN notify.notification n ON n.id = d.notification_id "
            "WHERE d.status = 'held' AND d.send_after <= :now ORDER BY d.send_after"
        ),
        {"now": now},
    ).mappings().all()  # fmt: skip
    for r in rows:
        status = _try_carry(s, sender, r, r["channel"])
        if status == "no_kind":
            _move(s, r["delivery_id"], "skipped", "The kind is no longer in the catalog")
        elif status == "queued":
            _move(s, r["delivery_id"], "queued", "Waiting for the delivery run")
        else:
            # carry() wrote a fresh delivery row for the record; the held row moves to skipped
            # with the pointer so the two read as one attempt.
            _move(s, r["delivery_id"], "skipped", f"Released: {status}")
    return len(rows)


def _carry_queued(s: Session, sender) -> int:
    """What a person's own session could not send (a resident's request reaching the team)
    goes now, as far as this run's role reaches; the rest stays queued."""
    rows = s.execute(
        text(
            "SELECT d.id AS delivery_id, d.channel, n.* FROM notify.delivery d "
            "JOIN notify.notification n ON n.id = d.notification_id "
            "WHERE d.status = 'queued' ORDER BY d.created_at"
        )
    ).mappings().all()  # fmt: skip
    carried = 0
    for r in rows:
        status = _try_carry(s, sender, r, r["channel"])
        if status == "no_kind":
            _move(s, r["delivery_id"], "skipped", "The kind is no longer in the catalog")
        elif status != "queued":
            _move(s, r["delivery_id"], "skipped", f"Carried: {status}")
            carried += 1
    return carried


def _move(s, delivery_id, status, reason):
    s.execute(
        text("UPDATE notify.delivery SET status = :st, reason = :r WHERE id = :i"),
        {"i": delivery_id, "st": status, "r": reason},
    )


def _send_summaries(s: Session, sender, now: datetime) -> int:
    """One email per person whose summary hour has come, carrying every bundled item."""
    people = s.execute(
        text(
            "SELECT DISTINCT n.party_id, st.summary_hour, n.property_id "
            "FROM notify.delivery d JOIN notify.notification n ON n.id = d.notification_id "
            "JOIN notify.setting st ON st.party_id = n.party_id "
            "WHERE d.status = 'bundled' AND st.summary_hour IS NOT NULL"
        )
    ).mappings().all()  # fmt: skip
    sent = 0
    for p in people:
        tz = ns._property_zone(s, p["property_id"])
        local = now.astimezone(tz)
        if local.hour < p["summary_hour"]:
            continue
        last = s.execute(
            text("SELECT max(sent_at) FROM notify.summary_run WHERE party_id = :p"),
            {"p": p["party_id"]},
        ).scalar()
        if last is not None and last.astimezone(tz).date() == local.date():
            continue  # today's summary has gone
        items = s.execute(
            text(
                "SELECT d.id AS delivery_id, n.title, n.body, n.created_at, n.property_id "
                "FROM notify.delivery d JOIN notify.notification n ON n.id = d.notification_id "
                "WHERE d.status = 'bundled' AND n.party_id = :p ORDER BY n.created_at"
            ),
            {"p": p["party_id"]},
        ).mappings().all()  # fmt: skip
        if not items:
            continue
        body = compose_summary([dict(i) for i in items], local, tz)
        prop = items[0]["property_id"] or p["property_id"]
        try:
            with s.begin_nested():
                result = send(
                    s,
                    sender or Sender(),
                    property_id=prop,
                    agreement_id=None,
                    party_id=p["party_id"],
                    channel="email",
                    purpose="account",
                    body=body,
                    subject=f"Your summary for {local.strftime('%A, %B')} {local.day}",
                )
            message_id, status, reason = result.id, result.status, result.reason
        except SendRefused as why:
            message_id, status, reason = None, "failed", str(why)
        except Exception:  # noqa: BLE001 - this role cannot send; the items stay bundled
            continue
        for i in items:
            _move(s, i["delivery_id"], "sent" if status in ("sent", "delivered") else status,
                  reason or "In the daily summary")  # fmt: skip
        s.execute(
            text(
                "INSERT INTO notify.summary_run (party_id, items, message_id) VALUES (:p, :n, :m)"
            ),
            {"p": p["party_id"], "n": len(items), "m": message_id},
        )
        sent += 1
    return sent


def compose_summary(items: list[dict], local: datetime, tz: ZoneInfo) -> str:
    lines = [f"Here is what happened since your last summary, {len(items)} "
             f"{'item' if len(items) == 1 else 'items'}.", ""]  # fmt: skip
    for i in items:
        when = i["created_at"].astimezone(tz).strftime("%a %-I:%M %p")
        lines.append(f"{when}  {i['title']}")
        lines.append(f"      {i['body']}")
        lines.append("")
    lines.append("You chose one summary a day. Change it any time under Notification Settings.")
    return "\n".join(lines)
