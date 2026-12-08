"""Preventive maintenance (decision 0043; F06.06; D02 v157 §15; D17 v94 S-04, S-09).

A template says what to do and how often: every so long (time), every so many hours,
cycles or gallons (meter), or at the start of a season. A plan applies a template at a
property, to one piece of equipment or to every piece of a kind. Generating turns each plan
that has come due into a service request of category preventive_maintenance, with a work
order when the plan names who does it, so it reaches the Service queue and the field phone
like any other request. The checklist is marked step by step on the phone; completing the
work resolves the request, and a step marked failed opens a corrective request that points
back to it.

Rulings held for the owner's veto (decision 0043):
- Time plans run on the calendar from their start date (the next due date follows the last
  due date, not the completion date), so the D17 calendar holds its shape.
- Seasons start on 1 March, 1 June, 1 September and 1 December, the months D17 v94 S-09
  gives each season.
- One open occurrence per plan and piece: work does not stack up behind itself.
- A step marked failed opens a corrective request; attention is noted on the record only.
- Planning life is the midpoint of InterNACHI's published range unless the piece has its own.
- A class plan covers community-owned pieces only; a resident-owned piece is planned one by
  one, where the community has taken its care on.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.service.service import _event, report_issue, resolve, schedule_work_order

SEASON_START = {"spring": (3, 1), "summer": (6, 1), "fall": (9, 1), "winter": (12, 1)}
SEASON_WORDS = {"spring": "Spring", "summer": "Summer", "fall": "Fall", "winter": "Winter"}
RESULTS = ("ok", "attention", "failed", "not_applicable")
# Intervals offered when a template is written; D17 v94 S-04 names these frequencies.
EVERY = (
    ("1 day", "Daily"),
    ("7 days", "Weekly"),
    ("1 month", "Monthly"),
    ("3 months", "Quarterly"),
    ("6 months", "Semi-annual"),
    ("1 year", "Annual"),
)
EVERY_WORDS = dict(EVERY)


class ChecklistOpen(ValueError):
    """Steps still unmarked when the work is completed."""

    def __init__(self, positions: list[int]):
        self.positions = positions
        super().__init__("Steps still to mark: " + ", ".join(str(p) for p in positions))


def _rows(session: Session, sql: str, **params) -> list[dict]:
    return [dict(r) for r in session.execute(text(sql), params).mappings()]


def _row(session: Session, sql: str, **params) -> dict | None:
    r = session.execute(text(sql), params).mappings().one_or_none()
    return dict(r) if r else None


def _value(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar()


def season_start(season: str, on_or_after: date) -> date:
    m, d = SEASON_START[season]
    start = date(on_or_after.year, m, d)
    return start if start >= on_or_after else date(on_or_after.year + 1, m, d)


# Templates and plans -----------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    instruction: str
    needs_photo: bool = False
    needs_reading: str | None = None


def create_template(
    session: Session,
    *,
    property_id: uuid.UUID,
    name: str,
    kind: str,
    trigger: str,
    source: str,
    steps: list[Step],
    make: str | None = None,
    every: str | None = None,
    every_meter: Decimal | None = None,
    season: str | None = None,
    lead_days: int = 7,
    est_minutes: int | None = None,
) -> uuid.UUID:
    if not steps:
        raise ValueError("A template needs at least one step.")
    tid = _value(
        session,
        "INSERT INTO service.pm_template (property_id, name, kind, make, trigger, every, "
        "every_meter, season, lead_days, est_minutes, source) VALUES (:p, :n, :k, :mk, :t, "
        "CAST(:ev AS interval), :em, :s, :ld, :m, :src) RETURNING id",
        p=property_id,
        n=name.strip(),
        k=kind,
        mk=(make or "").strip() or None,
        t=trigger,
        ev=every,
        em=every_meter,
        s=season,
        ld=lead_days,
        m=est_minutes,
        src=source.strip(),
    )
    for n, st in enumerate(steps, start=1):
        session.execute(
            text(
                "INSERT INTO service.pm_step (template_id, position, instruction, needs_photo, "
                "needs_reading) VALUES (:t, :n, :i, :ph, :r)"
            ),
            {
                "t": tid,
                "n": n,
                "i": st.instruction.strip(),
                "ph": st.needs_photo,
                "r": (st.needs_reading or "").strip() or None,
            },
        )
    return tid


def add_plan(
    session: Session,
    *,
    property_id: uuid.UUID,
    template_id: uuid.UUID,
    starts_on: date,
    equipment_id: uuid.UUID | None = None,
    kind: str | None = None,
    assignee: uuid.UUID | None = None,
    assignee_kind: str | None = None,
) -> uuid.UUID:
    return _value(
        session,
        "INSERT INTO service.pm_plan (property_id, template_id, equipment_id, kind, assignee, "
        "assignee_kind, starts_on) VALUES (:p, :t, :e, :k, :a, :ak, :s) RETURNING id",
        p=property_id,
        t=template_id,
        e=equipment_id,
        k=kind,
        a=assignee,
        ak=assignee_kind,
        s=starts_on,
    )


def retire_plan(session: Session, plan_id: uuid.UUID, why: str) -> None:
    session.execute(
        text(
            "UPDATE service.pm_plan SET retired_at = clock_timestamp(), retired_why = :w "
            "WHERE id = :p AND retired_at IS NULL"
        ),
        {"p": plan_id, "w": why.strip()},
    )


def record_reading(
    session: Session,
    equipment_id: uuid.UUID,
    reading: Decimal,
    *,
    by_party: uuid.UUID | None = None,
    at: datetime | None = None,
) -> uuid.UUID:
    return _value(
        session,
        "INSERT INTO inventory.meter_reading (equipment_id, reading, by_party, read_at) "
        "VALUES (:e, :r, :b, coalesce(:at, clock_timestamp())) RETURNING id",
        e=equipment_id,
        r=reading,
        b=by_party,
        at=at,
    )


# The schedule ------------------------------------------------------------------------------

# Every active plan and each active piece it covers, with its last occurrence, its open
# occurrence and its latest meter reading.
PAIRS_SQL = """
SELECT pl.id AS plan_id, pl.property_id, pl.starts_on, pl.assignee, pl.assignee_kind,
       t.id AS template_id, t.name AS template, t.trigger, t.every::text AS every,
       t.every_meter, t.season,
       t.lead_days, t.est_minutes, t.make AS template_make,
       e.id AS equipment_id, e.kind::text AS kind, e.label, e.place, e.space_id, e.make,
       e.model, e.meter_unit, sp.code AS site, en.shortcode,
       last.due_on AS last_due, last.due_meter AS last_meter,
       (last.due_on + t.every)::date AS time_next,
       op.id AS open_id, op.due_on AS open_due, op.issue_id AS open_issue,
       (SELECT r.reading FROM inventory.meter_reading r WHERE r.equipment_id = e.id
         ORDER BY r.read_at DESC, r.id DESC LIMIT 1) AS latest_reading,
       coalesce((SELECT r.reading FROM inventory.meter_reading r WHERE r.equipment_id = e.id
           AND r.read_at <= pl.created_at ORDER BY r.read_at DESC, r.id DESC LIMIT 1),
                (SELECT r.reading FROM inventory.meter_reading r WHERE r.equipment_id = e.id
           AND r.read_at > pl.created_at ORDER BY r.read_at, r.id LIMIT 1)) AS base_reading,
       (SELECT max(o.completed_at) FROM service.pm_occurrence o WHERE o.plan_id = pl.id
           AND o.equipment_id = e.id) AS last_done,
       concat_ws(' ', ap.given_name, ap.family_name) AS assignee_person,
       ap.organization_name AS assignee_org
  FROM service.pm_plan pl
  JOIN service.pm_template t ON t.id = pl.template_id
  JOIN inventory.equipment e ON e.property_id = pl.property_id AND e.retired_at IS NULL
       AND (e.id = pl.equipment_id OR (pl.equipment_id IS NULL AND e.kind::text = pl.kind
            AND e.owned_by = 'community'
            AND (t.make IS NULL OR lower(coalesce(e.make, '')) = lower(t.make))))
  JOIN entity.entity en ON en.id = pl.property_id
  LEFT JOIN inventory.space sp ON sp.id = e.space_id
  LEFT JOIN identity.party ap ON ap.id = pl.assignee
  LEFT JOIN LATERAL (SELECT o.due_on, o.due_meter FROM service.pm_occurrence o
                      WHERE o.plan_id = pl.id AND o.equipment_id = e.id
                      ORDER BY o.due_on DESC LIMIT 1) last ON true
  LEFT JOIN service.pm_occurrence op ON op.plan_id = pl.id AND op.equipment_id = e.id
       AND op.completed_at IS NULL AND op.skipped_at IS NULL
 WHERE pl.retired_at IS NULL AND t.retired_at IS NULL AND pl.property_id = ANY(:p)
"""


def where(r: dict) -> str:
    if r.get("site"):
        return f"Home site {r['site']}"
    return r.get("place") or ""


def piece_name(r: dict, kind_words: dict[str, str] | None = None) -> str:
    kind = (kind_words or {}).get(r["kind"], r["kind"].replace("_", " ").capitalize())
    bits = [kind]
    if r.get("label"):
        bits.append(r["label"])
    elif where(r):
        bits.append(where(r))
    return " · ".join(bits)


def _next_due(r: dict) -> tuple[date | None, Decimal | None]:
    """The next due date (time and season plans) or meter figure (meter plans)."""
    if r["trigger"] == "time":
        nxt = r["time_next"] if r["last_due"] else r["starts_on"]
        return max(nxt, r["starts_on"]), None
    if r["trigger"] == "season":
        after = r["last_due"] + timedelta(days=1) if r["last_due"] else r["starts_on"]
        return season_start(r["season"], max(after, r["starts_on"])), None
    base = r["last_meter"] if r["last_meter"] is not None else r["base_reading"]
    if base is None:
        return None, None
    return None, base + r["every_meter"]


def schedule(session: Session, property_ids: list, as_of: date) -> list[dict]:
    """Every covered piece under every active plan, with when it is next due and its state:
    overdue (open past its date), open, due (inside the lead window, not yet generated),
    upcoming, or no_reading (a meter plan with no reading yet)."""
    out = []
    for r in _rows(session, PAIRS_SQL, p=property_ids):
        r["next_due"], r["next_meter"] = _next_due(r)
        if r["open_id"]:
            r["state"] = "overdue" if r["open_due"] < as_of else "open"
            r["due_on"] = r["open_due"]
        elif r["trigger"] == "meter":
            if r["next_meter"] is None:
                r["state"], r["due_on"] = "no_reading", None
            else:
                reached = (r["latest_reading"] or 0) >= r["next_meter"]
                r["state"] = "due" if reached else "upcoming"
                r["due_on"] = as_of if reached else None
        else:
            r["due_on"] = r["next_due"]
            in_window = r["next_due"] - timedelta(days=r["lead_days"]) <= as_of
            r["state"] = "due" if in_window else "upcoming"
        out.append(r)
    order = {"overdue": 0, "open": 1, "due": 2, "upcoming": 3, "no_reading": 4}
    out.sort(key=lambda r: (order[r["state"]], r["due_on"] or date.max, r["template"]))
    return out


def generate(
    session: Session,
    property_ids: list,
    as_of: date,
    *,
    kind_words: dict[str, str] | None = None,
) -> list[uuid.UUID]:
    """Open a service request (and a work order when the plan names who does it) for every
    plan and piece that has come due. Safe to run again: a pair with open work is skipped,
    and an occurrence is unique per plan, piece and due date."""
    made = []
    for r in schedule(session, property_ids, as_of):
        if r["state"] != "due":
            continue
        due = r["due_on"]
        name = piece_name(r, kind_words)
        issue = report_issue(
            session,
            property_id=r["property_id"],
            category="preventive_maintenance",
            channel="scheduled",
            summary=f"{r['template']} · {name}",
            space_id=r["space_id"],
        )
        session.execute(
            text("UPDATE service.service_issue SET equipment_id = :e WHERE id = :i"),
            {"e": r["equipment_id"], "i": issue.id},
        )
        wo = None
        if r["assignee"]:
            if r["assignee_kind"] == "team_member":
                session.execute(
                    text("UPDATE service.service_issue SET assigned_to = :a WHERE id = :i"),
                    {"a": r["assignee"], "i": issue.id},
                )
                _event(session, issue.id, "assigned", None, r["assignee"], None)
            start = datetime.combine(due - timedelta(days=r["lead_days"]), datetime.min.time())
            access = None
            if r["assignee_kind"] == "vendor":
                # A vendor's access is bounded to the work (D24 v15 §09): from the lead
                # window to two weeks past the due date.
                end = datetime.combine(due + timedelta(days=14), datetime.min.time())
                access = (start.astimezone(), end.astimezone())
            wo = schedule_work_order(
                session,
                issue.id,
                assignee=r["assignee"],
                assignee_kind=r["assignee_kind"],
                resident_summary=f"Scheduled {r['template'].lower()} of the {name.lower()}",
                vendor_access=access,
            )
        made.append(
            _value(
                session,
                "INSERT INTO service.pm_occurrence (plan_id, equipment_id, due_on, due_meter, "
                "issue_id, work_order_id) VALUES (:p, :e, :d, :m, :i, :w) RETURNING id",
                p=r["plan_id"],
                e=r["equipment_id"],
                d=due,
                m=r["latest_reading"] if r["trigger"] == "meter" else None,
                i=issue.id,
                w=wo,
            )
        )
    return made


# The checklist and completing the work -----------------------------------------------------

OCCURRENCE_SQL = """
SELECT o.*, t.name AS template, t.source, t.est_minutes, t.id AS template_id,
       e.kind::text AS kind, e.label, e.place, e.space_id, e.meter_unit, sp.code AS site,
       i.property_id
  FROM service.pm_occurrence o
  JOIN service.pm_plan pl ON pl.id = o.plan_id
  JOIN service.pm_template t ON t.id = pl.template_id
  JOIN inventory.equipment e ON e.id = o.equipment_id
  JOIN service.service_issue i ON i.id = o.issue_id
  LEFT JOIN inventory.space sp ON sp.id = e.space_id
"""


def occurrence_for_issue(session: Session, issue_id: uuid.UUID) -> dict | None:
    return _row(session, OCCURRENCE_SQL + " WHERE o.issue_id = :i", i=issue_id)


def checklist(session: Session, occurrence_id: uuid.UUID) -> list[dict]:
    return _rows(
        session,
        "SELECT s.position, s.instruction, s.needs_photo, s.needs_reading, c.result, c.note, "
        "c.reading, c.photo_id, c.at FROM service.pm_occurrence o "
        "JOIN service.pm_plan pl ON pl.id = o.plan_id "
        "JOIN service.pm_step s ON s.template_id = pl.template_id "
        "LEFT JOIN service.pm_check c ON c.occurrence_id = o.id AND c.position = s.position "
        "WHERE o.id = :o ORDER BY s.position",
        o=occurrence_id,
    )


def mark(
    session: Session,
    occurrence_id: uuid.UUID,
    position: int,
    result: str,
    *,
    by_party: uuid.UUID | None,
    note: str | None = None,
    reading: Decimal | None = None,
    photo_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> None:
    """Mark one step. A step that asks for a reading needs one unless it is not applicable;
    a step that asks for a photo needs one when it is marked ok."""
    if result not in RESULTS:
        raise ValueError(result)
    step = _row(
        session,
        "SELECT s.needs_photo, s.needs_reading FROM service.pm_occurrence o "
        "JOIN service.pm_plan pl ON pl.id = o.plan_id JOIN service.pm_step s "
        "ON s.template_id = pl.template_id AND s.position = :n WHERE o.id = :o",
        o=occurrence_id,
        n=position,
    )
    if step is None:
        raise ValueError("No such step.")
    if step["needs_reading"] and result != "not_applicable" and reading is None:
        raise ValueError("This step asks for a reading.")
    if step["needs_photo"] and result == "ok" and photo_id is None:
        raise ValueError("This step asks for a photo.")
    session.execute(
        text(
            "INSERT INTO service.pm_check (occurrence_id, position, result, note, reading, "
            "photo_id, by_party, at) VALUES (:o, :n, :r, :note, :rd, :ph, :b, "
            "coalesce(:at, clock_timestamp()))"
        ),
        {
            "o": occurrence_id,
            "n": position,
            "r": result,
            "note": (note or "").strip() or None,
            "rd": reading,
            "ph": photo_id,
            "b": by_party,
            "at": at,
        },
    )


def open_steps_rows(session: Session, occurrence_id: uuid.UUID) -> list[dict]:
    return [s for s in checklist(session, occurrence_id) if s["result"] is None]


def open_steps(session: Session, occurrence_id: uuid.UUID) -> list[int]:
    return [s["position"] for s in open_steps_rows(session, occurrence_id)]


def complete(
    session: Session,
    occurrence_id: uuid.UUID,
    *,
    by_party: uuid.UUID | None,
    minutes: int | None = None,
    words: str = "",
    at: datetime | None = None,
    resolve_issue: bool = True,
) -> list[uuid.UUID]:
    """Finish the work: every step marked, the request resolved, the work order completed.
    Each step marked failed opens a corrective request on the same piece. Returns the
    corrective requests opened."""
    missing = open_steps(session, occurrence_id)
    if missing:
        raise ChecklistOpen(missing)
    o = _row(session, OCCURRENCE_SQL + " WHERE o.id = :o", o=occurrence_id)
    session.execute(
        text(
            "UPDATE service.pm_occurrence SET completed_at = coalesce(:at, clock_timestamp()), "
            "completed_by = :b, minutes = :m WHERE id = :o"
        ),
        {"o": occurrence_id, "b": by_party, "m": minutes, "at": at},
    )
    if o["work_order_id"]:
        session.execute(
            text(
                "UPDATE service.work_order SET completed_at = coalesce(:at, clock_timestamp()) "
                "WHERE id = :w AND completed_at IS NULL"
            ),
            {"w": o["work_order_id"], "at": at},
        )
    found = []
    for s in checklist(session, occurrence_id):
        if s["result"] != "failed":
            continue
        issue = report_issue(
            session,
            property_id=o["property_id"],
            category="routine_maintenance",
            channel="staff_observed",
            summary=f"Found on {o['template'].lower()}: {s['instruction']}",
            their_words=s["note"],
            space_id=o["space_id"],
            reported_at=at,
        )
        session.execute(
            text(
                "UPDATE service.service_issue SET equipment_id = :e, found_on_pm = :o WHERE id = :i"
            ),
            {"e": o["equipment_id"], "o": occurrence_id, "i": issue.id},
        )
        found.append(issue.id)
    if resolve_issue:
        note = words.strip() or f"{o['template']} completed."
        if found:
            note += f" {len(found)} corrective request{'s' if len(found) > 1 else ''} opened."
        resolve(session, o["issue_id"], note=note, by_party=by_party, at=at)
    return found


def skip(session: Session, occurrence_id: uuid.UUID, why: str, *, by_party=None) -> None:
    """Skip a piece of preventive work with a reason (the piece was out of service, the
    season did not come). The request is cancelled; the reason is on its history."""
    why = why.strip()
    if len(why) < 3:
        raise ValueError("Say why it is skipped.")
    o = _row(session, "SELECT issue_id FROM service.pm_occurrence WHERE id = :o", o=occurrence_id)
    session.execute(
        text(
            "UPDATE service.pm_occurrence SET skipped_at = clock_timestamp(), skipped_why = :w "
            "WHERE id = :o"
        ),
        {"o": occurrence_id, "w": why},
    )
    _event(session, o["issue_id"], "cancelled", f"Preventive work skipped: {why}", by_party, None)
    session.execute(
        text("UPDATE service.service_issue SET status = 'cancelled' WHERE id = :i"),
        {"i": o["issue_id"]},
    )


# Compliance and the replacement forecast ---------------------------------------------------


def compliance(session: Session, property_ids: list, as_of: date, days: int = 90) -> dict:
    """Preventive work due in the last `days` days: how much was done by its due date, how
    much late, how much is still open past its date, how much was skipped."""
    r = _row(
        session,
        "SELECT count(*) AS due, "
        "count(*) FILTER (WHERE o.completed_at IS NOT NULL "
        "  AND (o.completed_at AT TIME ZONE pp.time_zone)::date <= o.due_on) AS on_time, "
        "count(*) FILTER (WHERE o.completed_at IS NOT NULL "
        "  AND (o.completed_at AT TIME ZONE pp.time_zone)::date > o.due_on) AS late, "
        "count(*) FILTER (WHERE o.completed_at IS NULL AND o.skipped_at IS NULL "
        "  AND o.due_on < :d) AS overdue, "
        "count(*) FILTER (WHERE o.skipped_at IS NOT NULL) AS skipped "
        "FROM service.pm_occurrence o JOIN service.pm_plan pl ON pl.id = o.plan_id "
        "JOIN inventory.property_profile pp ON pp.entity_id = pl.property_id "
        "WHERE pl.property_id = ANY(:p) AND o.due_on <= :d AND o.due_on > :d - :n",
        p=property_ids,
        d=as_of,
        n=days,
    )
    counted = (r["due"] or 0) - (r["skipped"] or 0)
    r["rate"] = None if counted <= 0 else round(100 * r["on_time"] / counted)
    r["days"] = days
    return r


def forecast(session: Session, property_ids: list, today: date, years: int = 10) -> dict:
    """Community-owned equipment by the year its planning life runs out, with the
    replacement cost on file. A piece with no install date cannot be placed and is counted
    apart; a piece past its life is counted in the current year."""
    rows = _rows(
        session,
        "SELECT q.id, q.kind::text AS kind, q.label, q.place, sp.code AS site, q.make, "
        "q.model, q.installed_on, q.replacement_cost, en.shortcode, "
        "coalesce(q.expected_life_years, l.planning_years) AS life, "
        "q.expected_life_years IS NOT NULL AS own_life "
        "FROM inventory.equipment q JOIN entity.entity en ON en.id = q.property_id "
        "LEFT JOIN inventory.space sp ON sp.id = q.space_id "
        "LEFT JOIN inventory.equipment_life l ON l.kind = q.kind::text "
        "WHERE q.property_id = ANY(:p) AND q.retired_at IS NULL AND q.owned_by = 'community'",
        p=property_ids,
    )
    by_year: dict[int, dict] = {
        y: {"year": y, "count": 0, "cost": Decimal(0), "uncosted": 0, "pieces": []}
        for y in range(today.year, today.year + years)
    }
    undated, no_life = [], []
    for r in rows:
        if r["life"] is None:
            no_life.append(r)
            continue
        if r["installed_on"] is None:
            undated.append(r)
            continue
        end = r["installed_on"] + timedelta(days=round(float(r["life"]) * 365.25))
        r["life_ends"] = end
        year = max(end.year, today.year)
        r["past_life"] = end < today
        if year not in by_year:
            continue
        b = by_year[year]
        b["count"] += 1
        b["pieces"].append(r)
        if r["replacement_cost"] is None:
            b["uncosted"] += 1
        else:
            b["cost"] += r["replacement_cost"]
    return {
        "years": list(by_year.values()),
        "undated": undated,
        "no_life": no_life,
        "total": sum(b["cost"] for b in by_year.values()),
        "uncosted": sum(b["uncosted"] for b in by_year.values()),
    }
