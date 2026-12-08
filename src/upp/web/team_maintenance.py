"""Maintenance (decision 0043): the preventive maintenance calendar, its templates, the
plans on each piece of equipment, compliance and the replacement forecast.

- /team/maintenance: what is overdue, open, due and coming, with the on-time rate over 90
  days and the replacement forecast; one button opens the work that has come due.
- /team/maintenance/templates: the platform library (the seasons the canon names) and the
  property's own templates, by manufacturer where one is named, each with its source.
- On each piece of equipment: its plans, meter, lifecycle and preferred vendor.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import DBAPIError

from upp.service import pm
from upp.web.core import form_of, go, page
from upp.web.team import _base, _today, properties, team_door
from upp.web.team_assets import KIND_WORDS, KINDS

router = APIRouter(prefix="/team")

STATES = ("all", "overdue", "open", "due", "upcoming")
STATE_WORDS = {
    "overdue": "Overdue",
    "open": "Open",
    "due": "Due, not yet opened",
    "upcoming": "Upcoming",
    "no_reading": "Needs a meter reading",
}
TRIGGERS = (
    ("time", "Every so long"),
    ("meter", "Every so many on the meter"),
    ("season", "At the start of a season"),
)
# How PostgreSQL spells each offered interval as text.
EVERY_TEXT = {
    "1 day": "Daily",
    "7 days": "Weekly",
    "1 mon": "Monthly",
    "3 mons": "Quarterly",
    "6 mons": "Semi-annual",
    "1 year": "Annual",
}
METER_UNITS = (
    ("hours", "Run hours"),
    ("cycles", "Cycles"),
    ("gallons", "Gallons"),
    ("miles", "Miles"),
    ("starts", "Starts"),
)


def _today_for(d) -> date:
    props = properties(d)
    return _today(props[0]["time_zone"]) if props else date.today()


def every_words(r: dict) -> str:
    if r["trigger"] == "season":
        return f"Each {pm.SEASON_WORDS[r['season']].lower()}"
    if r["trigger"] == "meter":
        n = r["every_meter"]
        return f"Every {n.normalize():f} on the meter"
    raw = str(r["every"])
    return EVERY_TEXT.get(raw, f"Every {raw}")


def _decimal(raw) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return v if v.is_finite() else None


def _day(raw) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip()) if (raw or "").strip() else None
    except ValueError:
        return None


def _decorate(rows: list[dict]) -> list[dict]:
    for r in rows:
        r["kind_words"] = KIND_WORDS.get(r["kind"], r["kind"])
        r["piece"] = pm.piece_name(r, KIND_WORDS)
        r["where"] = pm.where(r)
        r["state_words"] = STATE_WORDS[r["state"]]
        r["who"] = r["assignee_org"] or (r["assignee_person"] or "").strip() or None
    return rows


@router.get("/maintenance")
def maintenance(request: Request, show: str = "all", kind: str = ""):
    show = show if show in STATES else "all"
    kind = kind if kind in KIND_WORDS else ""
    with team_door(request) as d:
        ctx = _base(d, "maintenance")
        today = _today_for(d)
        rows = _decorate(pm.schedule(d.session, d.team_properties, today))
        counts = {s: sum(1 for r in rows if r["state"] == s) for s in STATES[1:]}
        counts["all"] = len(rows)
        soon = sum(
            1
            for r in rows
            if r["state"] in ("due", "upcoming")
            and r["due_on"]
            and r["due_on"] <= today + timedelta(days=30)
        )
        shown = [r for r in rows if show == "all" or r["state"] == show]
        if kind:
            shown = [r for r in shown if r["kind"] == kind]
        return page(
            request,
            "team/maintenance.html",
            d,
            **ctx,
            tab="schedule",
            rows=shown,
            counts=counts,
            soon=soon,
            show=show,
            kind=kind,
            kinds=KINDS,
            today=today,
            compliance=pm.compliance(d.session, d.team_properties, today),
            forecast=pm.forecast(d.session, d.team_properties, today),
            every_words=every_words,
            kind_words=KIND_WORDS,
            problem=request.query_params.get("problem"),
        )


@router.post("/maintenance/generate")
async def generate(request: Request):
    with team_door(request) as d:
        await form_of(request, d)
        made = pm.generate(d.session, d.team_properties, _today_for(d), kind_words=KIND_WORDS)
    return go("/team/maintenance?show=open", "pm_generated" if made else "pm_none_due")


# Templates ---------------------------------------------------------------------------------


def templates(d, kind: str | None = None) -> list[dict]:
    sql = (
        "SELECT t.*, t.every::text AS every, e.shortcode, (SELECT count(*) FROM service.pm_step s "
        "WHERE s.template_id = t.id) AS steps, (SELECT count(*) FROM service.pm_plan pl "
        "WHERE pl.template_id = t.id AND pl.retired_at IS NULL AND pl.property_id = ANY(:p)) "
        "AS plans FROM service.pm_template t LEFT JOIN entity.entity e ON e.id = t.property_id "
        "WHERE t.retired_at IS NULL AND (t.property_id IS NULL OR t.property_id = ANY(:p))"
    )
    params: dict = {"p": d.team_properties}
    if kind:
        sql += " AND t.kind = :k"
        params["k"] = kind
    rows = [dict(r) for r in d.rows(sql + " ORDER BY t.kind, t.make NULLS FIRST, t.name", **params)]
    for r in rows:
        r["kind_words"] = KIND_WORDS.get(r["kind"], r["kind"])
        r["every_words"] = every_words(r)
    return rows


@router.get("/maintenance/templates")
def templates_page(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "maintenance")
        rows = templates(d)
        steps = {}
        for r in d.rows(
            "SELECT template_id, position, instruction, needs_photo, needs_reading "
            "FROM service.pm_step WHERE template_id = ANY(:t) ORDER BY template_id, position",
            t=[r["id"] for r in rows],
        ):
            steps.setdefault(r["template_id"], []).append(r)
        return page(
            request,
            "team/maintenance_templates.html",
            d,
            **ctx,
            tab="templates",
            templates=rows,
            steps=steps,
            kinds=KINDS,
            triggers=TRIGGERS,
            everys=pm.EVERY,
            seasons=pm.SEASON_WORDS,
            problem=request.query_params.get("problem"),
        )


def parse_steps(raw: str) -> list[pm.Step]:
    """One step per line. A line ending "(photo)" asks for a photo; "(reading: psi)" asks
    for a figure in that unit."""
    out = []
    for line in (raw or "").splitlines():
        line = line.strip().lstrip("-•*0123456789. ").strip()
        if not line:
            continue
        photo, reading = False, None
        while line.endswith(")") and "(" in line:
            head, _, tail = line.rpartition("(")
            tag = tail[:-1].strip()
            if tag.lower() == "photo":
                photo = True
            elif tag.lower().startswith("reading:") and tag[8:].strip():
                reading = tag[8:].strip()
            else:
                break
            line = head.strip()
        if line:
            out.append(pm.Step(line, photo, reading))
    return out


@router.post("/maintenance/templates")
async def add_template(request: Request):
    back = "/team/maintenance/templates?problem=template#add"
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        trigger = form.get("trigger", "")
        kind = form.get("kind", "")
        name = (form.get("name") or "").strip()
        source = (form.get("source") or "").strip()
        steps = parse_steps(form.get("steps") or "")
        every = form.get("every") if trigger == "time" else None
        meter = _decimal(form.get("every_meter")) if trigger == "meter" else None
        season = form.get("season") if trigger == "season" else None
        try:
            lead = int(form.get("lead_days") or 7)
            minutes = (
                int(form.get("est_minutes")) if (form.get("est_minutes") or "").strip() else None
            )
        except ValueError:
            return go(back)
        ok = (
            name
            and kind in KIND_WORDS
            and len(source) >= 5
            and steps
            and 0 <= lead <= 60
            and (minutes is None or 1 <= minutes <= 2880)
            and (
                (trigger == "time" and every in pm.EVERY_WORDS)
                or (trigger == "meter" and meter is not None and meter > 0)
                or (trigger == "season" and season in pm.SEASON_WORDS)
            )
        )
        if not ok:
            return go(back)
        pm.create_template(
            d.session,
            property_id=props[0]["id"],
            name=name,
            kind=kind,
            make=form.get("make"),
            trigger=trigger,
            every=every,
            every_meter=meter,
            season=season,
            lead_days=lead,
            est_minutes=minutes,
            source=source,
            steps=steps,
        )
    return go("/team/maintenance/templates", "pm_template_added")


# On a piece of equipment ------------------------------------------------------------------


def _piece(d, equipment_id: uuid.UUID) -> dict:
    row = d.row(
        "SELECT q.*, q.kind::text AS kind FROM inventory.equipment q WHERE q.id = :q "
        "AND q.property_id = ANY(:p)",
        q=equipment_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such equipment at your community.")
    return dict(row)


def equipment_context(d, e: dict, today: date) -> dict:
    """What the equipment page shows about preventive work, meter, lifecycle and vendor."""
    plans = _decorate(
        [
            r
            for r in pm.schedule(d.session, [e["property_id"]], today)
            if r["equipment_id"] == e["id"]
        ]
    )
    plan_ids = {r["plan_id"] for r in plans}
    for r in plans:
        r["every_words"] = every_words(r)
    offered = [
        t
        for t in templates(d, e["kind"])
        if (not t["make"] or (e["make"] or "").lower() == t["make"].lower())
        and (t["property_id"] is None or t["property_id"] == e["property_id"])
    ]
    readings = d.rows(
        "SELECT reading, read_at FROM inventory.meter_reading WHERE equipment_id = :q "
        "ORDER BY read_at DESC LIMIT 5",
        q=e["id"],
    )
    life = d.row(
        "SELECT planning_years, low_years, high_years, source FROM inventory.equipment_life "
        "WHERE kind = :k",
        k=e["kind"],
    )
    years = e["expected_life_years"] or (life["planning_years"] if life else None)
    ends = (
        e["installed_on"] + timedelta(days=round(float(years) * 365.25))
        if years and e["installed_on"]
        else None
    )
    done = d.row(
        "SELECT count(*) FILTER (WHERE o.completed_at IS NOT NULL) AS done, "
        "count(*) FILTER (WHERE o.completed_at IS NULL AND o.skipped_at IS NULL "
        "AND o.due_on < :t) AS overdue, coalesce(sum(o.minutes), 0) AS minutes, "
        "max(o.completed_at) AS last FROM service.pm_occurrence o WHERE o.equipment_id = :q",
        q=e["id"],
        t=today,
    )
    vendor = None
    if e["preferred_vendor_id"]:
        vendor = d.row(
            "SELECT v.id, v.phone, v.email, p.organization_name AS name FROM service.vendor v "
            "JOIN identity.party p ON p.id = v.party_id WHERE v.id = :v",
            v=e["preferred_vendor_id"],
        )
    vendors = d.rows(
        "SELECT v.id, p.organization_name AS name FROM service.vendor v JOIN identity.party p "
        "ON p.id = v.party_id WHERE v.retired_at IS NULL AND (v.home_property_id = :pr "
        "OR EXISTS (SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = v.id "
        "AND vp.property_id = :pr)) ORDER BY 2",
        pr=e["property_id"],
    )
    team = d.rows(
        "SELECT p.id, concat_ws(' ', p.given_name, p.family_name) AS name "
        "FROM identity.party_role r JOIN identity.party p ON p.id = r.party_id "
        "WHERE r.entity_id = :p AND r.role = 'team_member' AND r.valid @> now() ORDER BY 2",
        p=e["property_id"],
    )
    return {
        "plans": plans,
        "plan_ids": plan_ids,
        "offered": offered,
        "readings": readings,
        "life": life,
        "life_years": years,
        "life_ends": ends,
        "pm_done": done,
        "vendor": vendor,
        "vendors": vendors,
        "team": team,
        "meter_units": METER_UNITS,
        "every_words": every_words,
    }


@router.post("/assets/equipment/{equipment_id}/plans")
async def add_plan(request: Request, equipment_id: uuid.UUID):
    back = f"/team/assets/equipment/{equipment_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _piece(d, equipment_id)
        if e["retired_at"] is not None:
            return go(back + "?problem=retired")
        try:
            template = uuid.UUID(form.get("template_id") or "")
        except ValueError:
            return go(back + "?problem=plan#pm")
        if not any(t["id"] == template for t in templates(d, e["kind"])):
            return go(back + "?problem=plan#pm")
        starts = _day(form.get("starts_on")) or _today_for(d)
        who = (form.get("assignee") or "").strip()
        assignee, kind = None, None
        if who:
            k, _, raw = who.partition(":")
            try:
                assignee = uuid.UUID(raw)
            except ValueError:
                return go(back + "?problem=plan#pm")
            if k == "team":
                kind = "team_member"
            elif k == "vendor":
                kind = "vendor"
                assignee = d.value("SELECT party_id FROM service.vendor WHERE id = :v", v=assignee)
            if kind is None or assignee is None:
                return go(back + "?problem=plan#pm")
        scope = form.get("scope")
        try:
            with d.session.begin_nested():
                pm.add_plan(
                    d.session,
                    property_id=e["property_id"],
                    template_id=template,
                    equipment_id=None if scope == "kind" else equipment_id,
                    kind=e["kind"] if scope == "kind" else None,
                    assignee=assignee,
                    assignee_kind=kind,
                    starts_on=starts,
                )
        except DBAPIError:  # the database refuses a duplicate or a mismatch
            return go(back + "?problem=plan_exists#pm")
    return go(back + "#pm", "pm_plan_added")


@router.post("/maintenance/plans/{plan_id}/retire")
async def retire_plan(request: Request, plan_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        back = form.get("back") or "/team/maintenance"
        if not back.startswith("/team/"):
            back = "/team/maintenance"
        why = (form.get("why") or "").strip()
        if not d.value(
            "SELECT 1 FROM service.pm_plan WHERE id = :p AND property_id = ANY(:pr)",
            p=plan_id,
            pr=d.team_properties,
        ):
            raise HTTPException(404)
        if len(why) < 3:
            return go(back + ("&" if "?" in back else "?") + "problem=retire_plan")
        pm.retire_plan(d.session, plan_id, why)
    return go(back, "pm_plan_retired")


@router.post("/assets/equipment/{equipment_id}/reading")
async def add_reading(request: Request, equipment_id: uuid.UUID):
    back = f"/team/assets/equipment/{equipment_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _piece(d, equipment_id)
        value = _decimal(form.get("reading"))
        latest = d.value(
            "SELECT max(reading) FROM inventory.meter_reading WHERE equipment_id = :q",
            q=equipment_id,
        )
        if not e["meter_unit"] or value is None or value < 0 or (latest and value < latest):
            return go(back + "?problem=reading#meter")
        pm.record_reading(d.session, equipment_id, value, by_party=d.party_id)
    return go(back + "#meter", "reading_saved")


@router.post("/assets/equipment/{equipment_id}/lifecycle")
async def lifecycle(request: Request, equipment_id: uuid.UUID):
    """Shut-off location, preferred vendor, expected life, replacement cost and meter."""
    back = f"/team/assets/equipment/{equipment_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _piece(d, equipment_id)
        if e["retired_at"] is not None:
            return go(back + "?problem=retired")
        life = (
            _decimal(form.get("expected_life_years")) if form.get("expected_life_years") else None
        )
        cost = _decimal(form.get("replacement_cost")) if form.get("replacement_cost") else None
        unit = form.get("meter_unit") or None
        vendor = (form.get("preferred_vendor_id") or "").strip()
        try:
            vendor_id = uuid.UUID(vendor) if vendor else None
        except ValueError:
            return go(back + "?problem=lifecycle#life")
        if (
            (form.get("expected_life_years") and (life is None or not 0.5 <= life <= 100))
            or (form.get("replacement_cost") and (cost is None or cost < 0))
            or (unit and unit not in dict(METER_UNITS))
            or (
                e["meter_unit"]
                and unit != e["meter_unit"]
                and d.value(
                    "SELECT 1 FROM inventory.meter_reading WHERE equipment_id = :q LIMIT 1",
                    q=equipment_id,
                )
            )
        ):
            return go(back + "?problem=lifecycle#life")
        if vendor_id and not d.value(
            "SELECT 1 FROM service.vendor v WHERE v.id = :v AND v.retired_at IS NULL AND "
            "(v.home_property_id = :p OR EXISTS (SELECT 1 FROM service.vendor_property vp "
            "WHERE vp.vendor_id = v.id AND vp.property_id = :p))",
            v=vendor_id,
            p=e["property_id"],
        ):
            return go(back + "?problem=lifecycle#life")
        d.value(
            "UPDATE inventory.equipment SET shut_off_location = :s, preferred_vendor_id = :v, "
            "expected_life_years = :l, replacement_cost = :c, meter_unit = :u WHERE id = :q "
            "RETURNING id",
            s=(form.get("shut_off_location") or "").strip() or None,
            v=vendor_id,
            l=life,
            c=cost,
            u=unit,
            q=equipment_id,
        )
    return go(back + "#life", "equipment_updated")


# Skipping from the console ----------------------------------------------------------------


@router.post("/requests/{issue_id}/pm-skip")
async def skip(request: Request, issue_id: uuid.UUID):
    back = f"/team/requests/{issue_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        o = d.row(
            "SELECT o.id, o.completed_at, o.skipped_at FROM service.pm_occurrence o "
            "JOIN service.service_issue i ON i.id = o.issue_id WHERE o.issue_id = :i "
            "AND i.property_id = ANY(:p)",
            i=issue_id,
            p=d.team_properties,
        )
        if o is None:
            raise HTTPException(404)
        why = (form.get("why") or "").strip()
        if o["completed_at"] or o["skipped_at"] or len(why) < 3:
            return go(back + "?problem=skip")
        pm.skip(d.session, o["id"], why, by_party=d.party_id)
    return go(back, "pm_skipped")
