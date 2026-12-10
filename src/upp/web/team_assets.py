"""Properties, owners and assets at the portfolio level (decision 0028).

- Properties: every property under the caller's access, with its owner and its figures.
- Owners: the entities that own those properties, from the ownership register, with the
  share and since when; and how many homes residents own.
- Assets: what the team keeps track of on the ground. Homes (from the home register and
  their placements) and equipment (the equipment register: washers and dryers, air
  conditioners and furnaces, water heaters, appliances, pool plant), filtered by kind,
  each with where it sits, who owns it, its warranty and its service history.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request

from upp.web.core import form_of, go, page
from upp.web.team import _base, _today, properties, team_door
from upp.web.team_portfolio import portfolio

router = APIRouter(prefix="/team")

KINDS = (
    ("washer", "Washer"),
    ("dryer", "Dryer"),
    ("air_conditioner", "Air conditioner"),
    ("furnace", "Furnace"),
    ("heat_pump", "Heat pump"),
    ("water_heater", "Water heater"),
    ("refrigerator", "Refrigerator"),
    ("range", "Range"),
    ("dishwasher", "Dishwasher"),
    ("pool_equipment", "Pool equipment"),
    ("boiler", "Boiler"),
    ("generator", "Generator"),
    ("well_pump", "Well pump"),
    ("lift_station", "Lift station"),
    ("water_treatment", "Water treatment"),
    ("irrigation", "Irrigation"),
    ("fire_safety", "Fire and life safety"),
    ("roof", "Roof"),
    ("other", "Other"),
)
KIND_WORDS = dict(KINDS)
GROUPS = (
    ("all", "Everything", None),
    ("homes", "Homes", None),
    ("laundry", "Washers and dryers", {"washer", "dryer"}),
    ("hvac", "Heating and cooling", {"air_conditioner", "furnace", "heat_pump"}),
    ("water", "Water heaters", {"water_heater"}),
    ("appliances", "Appliances", {"refrigerator", "range", "dishwasher"}),
    (
        "plant",
        "Community plant",
        {
            "boiler",
            "generator",
            "well_pump",
            "lift_station",
            "water_treatment",
            "irrigation",
            "fire_safety",
            "roof",
        },
    ),
    ("other", "Other", {"pool_equipment", "other"}),
)
WARRANTY_SOON = 90  # days

OWNERS_SQL = """
SELECT o.parent_id AS id, coalesce(p.display_name, p.legal_name) AS name, p.legal_name,
       p.shortcode, p.kind::text AS kind, o.child_id AS property_id,
       coalesce(c.display_name, c.legal_name) AS property, c.shortcode AS property_code,
       o.percentage, lower(o.valid) AS since
  FROM entity.ownership o
  JOIN entity.entity p ON p.id = o.parent_id
  JOIN entity.entity c ON c.id = o.child_id
 WHERE o.child_id = ANY(:p) AND o.valid @> current_date
 ORDER BY 2, 7
"""

HOMES_SQL = """
SELECT h.id, h.serial_number, h.manufacturer, h.model_year, h.title_state, h.title_number,
       sp.id AS space_id, sp.code AS site, sp.property_id, e.shortcode, lower(hp.valid) AS since,
       CASE WHEN h.owner_party_id IS NOT NULL THEN 'resident'
            WHEN h.owner_entity_id IS NOT NULL THEN 'community' ELSE NULL END AS owned_by,
       (SELECT count(*) FROM service.service_issue i WHERE i.space_id = sp.id) AS requests
  FROM inventory.home h
  JOIN inventory.home_placement hp ON hp.home_id = h.id AND hp.valid @> current_date
  JOIN inventory.space sp ON sp.id = hp.lot_id
  JOIN entity.entity e ON e.id = sp.property_id
 WHERE sp.property_id = ANY(:p)
"""

EQUIPMENT_SQL = """
SELECT q.*, q.kind::text AS kind, sp.code AS site, e.shortcode,
       (SELECT count(*) FROM service.service_issue i WHERE i.equipment_id = q.id) AS requests,
       (SELECT count(*) FROM service.service_issue i WHERE i.equipment_id = q.id
           AND i.status IN ('open', 'responded')) AS open_requests
  FROM inventory.equipment q
  LEFT JOIN inventory.space sp ON sp.id = q.space_id
  JOIN entity.entity e ON e.id = q.property_id
 WHERE q.property_id = ANY(:p)
"""


def owners(d) -> list[dict]:
    rows = [dict(r) for r in d.rows(OWNERS_SQL, p=d.all_properties)]
    grouped: dict[uuid.UUID, dict] = {}
    for r in rows:
        g = grouped.setdefault(
            r["id"],
            {k: r[k] for k in ("id", "name", "legal_name", "shortcode", "kind")} | {"holds": []},
        )
        g["holds"].append(r)
    return list(grouped.values())


def warranty_state(until: date | None, today: date) -> str:
    if until is None:
        return "none"
    if until < today:
        return "expired"
    return "soon" if until <= today + timedelta(days=WARRANTY_SOON) else "covered"


def equipment(d, props: list, today: date, *, space_id=None, retired=False) -> list[dict]:
    sql = EQUIPMENT_SQL + ("" if retired else " AND q.retired_at IS NULL")
    params = {"p": props}
    if space_id is not None:
        sql += " AND q.space_id = :s"
        params["s"] = space_id
    rows = [dict(r) for r in d.rows(sql + " ORDER BY q.kind, coalesce(sp.code, q.place)", **params)]
    for r in rows:
        r["kind_words"] = KIND_WORDS[r["kind"]]
        r["warranty"] = warranty_state(r["warranty_until"], today)
    return rows


def asset_counts(d) -> dict:
    row = d.row(
        "SELECT (SELECT count(*) FROM inventory.home_placement hp JOIN inventory.space sp "
        "ON sp.id = hp.lot_id WHERE hp.valid @> current_date AND sp.property_id = ANY(:p)) "
        "AS homes, (SELECT count(*) FROM inventory.equipment q WHERE q.retired_at IS NULL "
        "AND q.property_id = ANY(:p)) AS equipment",
        p=d.team_properties,
    )
    return dict(row) if row else {"homes": 0, "equipment": 0}


def _today_for(d) -> date:
    props = properties(d)
    return _today(props[0]["time_zone"]) if props else date.today()


@router.get("/properties")
def properties_page(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "properties")
        data = portfolio(d)
        held = {}
        for o in owners(d):
            for h in o["holds"]:
                held.setdefault(h["property_id"], []).append(o | {"percentage": h["percentage"]})
        return page(
            request,
            "team/properties.html",
            d,
            **{**ctx, "scope": None},
            **data,
            held=held,
        )


def owners_render(request: Request, d, *, problem=None, f=None, status=200):
    ctx = _base(d, "owners")
    resident_homes = d.value(
        "SELECT count(*) FROM inventory.home h JOIN inventory.home_placement hp "
        "ON hp.home_id = h.id AND hp.valid @> current_date JOIN inventory.space sp "
        "ON sp.id = hp.lot_id WHERE sp.property_id = ANY(:p) AND h.owner_party_id "
        "IS NOT NULL",
        p=d.all_properties,
    )
    from upp.web.team_entities import ADDABLE_KINDS, _options

    resp = page(
        request,
        "team/owners.html",
        d,
        **{**ctx, "scope": None},
        owners=owners(d),
        resident_homes=resident_homes,
        properties_count=len(d.all_properties),
        entity_options=_options(d),
        props_options=[(a["id"], f"{a['shortcode']} · {a['name']}") for a in ctx["assets"]],
        kinds=ADDABLE_KINDS,
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/owners")
def owners_page(request: Request):
    with team_door(request) as d:
        return owners_render(request, d)


@router.get("/assets")
def assets_page(request: Request, show: str = "all", q: str = ""):
    groups = {k: kinds for k, _, kinds in GROUPS}
    show = show if show in groups else "all"
    with team_door(request) as d:
        ctx = _base(d, "assets")
        today = _today_for(d)
        homes = [
            dict(r)
            for r in d.rows(HOMES_SQL + " ORDER BY e.shortcode, sp.code", p=d.team_properties)
        ]
        gear = equipment(d, d.team_properties, today)
        needle = q.strip().casefold()
        if needle:

            def hit(*vals):
                return any(needle in (str(v) if v is not None else "").casefold() for v in vals)

            homes = [h for h in homes if hit(h["site"], h["serial_number"], h["manufacturer"])]
            gear = [
                g
                for g in gear
                if hit(
                    g["site"],
                    g["place"],
                    g["serial_number"],
                    g["make"],
                    g["model"],
                    g["kind_words"],
                    g["label"],
                )
            ]
        counts = {"all": len(homes) + len(gear), "homes": len(homes)}
        for k, _, kinds in GROUPS:
            if kinds is not None:
                counts[k] = sum(1 for g in gear if g["kind"] in kinds)
        shown_gear = (
            []
            if show == "homes"
            else [g for g in gear if groups[show] is None or g["kind"] in groups[show]]
        )
        sites = d.rows(
            "SELECT id, code FROM inventory.space WHERE property_id = ANY(:p) "
            "AND inventory.is_rentable(space_type) AND space_type NOT IN ('amenity', "
            "'event_space') "
            "AND retired_at IS NULL ORDER BY code",
            p=d.team_properties,
        )
        return page(
            request,
            "team/assets.html",
            d,
            **ctx,
            show=show,
            q=q,
            groups=GROUPS,
            counts=counts,
            homes=homes if show in ("all", "homes") else [],
            gear=shown_gear,
            laundry=sum(1 for g in gear if g["kind"] in ("washer", "dryer")),
            soon=sum(1 for g in gear if g["warranty"] == "soon"),
            expired=sum(1 for g in gear if g["warranty"] == "expired"),
            kinds=KINDS,
            sites=sites,
            today=today,
            problem=request.query_params.get("problem"),
            add_site=request.query_params.get("site", ""),
        )


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip()) if (raw or "").strip() else None
    except ValueError:
        return None


@router.post("/assets/equipment")
async def add_equipment(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]
        kind = form.get("kind", "")
        owned_by = form.get("owned_by", "")
        site = (form.get("site") or "").strip()
        place = (form.get("place") or "").strip() or None
        space_id = None
        if site:
            space_id = d.value(
                "SELECT id FROM inventory.space WHERE property_id = :p AND code = :c "
                "AND retired_at IS NULL",
                p=prop["id"],
                c=site,
            )
        installed, warranty = _day(form.get("installed_on")), _day(form.get("warranty_until"))
        ok = (
            kind in KIND_WORDS
            and owned_by in ("community", "resident")
            and ((space_id is not None) != (place is not None))
            and not (site and space_id is None)
            and not (installed and warranty and warranty < installed)
        )
        if not ok:
            return go("/team/assets?problem=equipment#add", None)

        def clean(k):
            return (form.get(k) or "").strip() or None

        new = d.value(
            "INSERT INTO inventory.equipment (property_id, space_id, place, kind, owned_by, make, "
            "model, serial_number, installed_on, warranty_until, label) VALUES (:p, :s, :pl, "
            "CAST(:k AS inventory.equipment_kind), :o, :mk, :md, :sn, :i, :w, :l) RETURNING id",
            p=prop["id"],
            s=space_id,
            pl=place,
            k=kind,
            o=owned_by,
            mk=clean("make"),
            md=clean("model"),
            sn=clean("serial_number"),
            i=installed,
            w=warranty,
            l=clean("label"),
        )
    return go(f"/team/assets/equipment/{new}", "equipment_added")


def _piece_or_404(d, equipment_id: uuid.UUID) -> dict:
    row = d.row(EQUIPMENT_SQL + " AND q.id = :q", p=d.team_properties, q=equipment_id)
    if row is None:
        raise HTTPException(404, "No such equipment at your community.")
    return dict(row)


@router.get("/assets/equipment/{equipment_id}")
def equipment_detail(request: Request, equipment_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "assets")
        e = _piece_or_404(d, equipment_id)
        today = _today_for(d)
        e["kind_words"] = KIND_WORDS[e["kind"]]
        e["warranty"] = warranty_state(e["warranty_until"], today)
        history = d.rows(
            "SELECT i.id, i.summary, i.status, i.reported_at, i.resolved_at, i.category, "
            "o.due_on, o.completed_at AS pm_done, o.minutes, "
            "(SELECT COALESCE(-sum(m.value), 0) FROM supply.movement m "
            "WHERE m.issue_id = i.id) AS parts_cost "
            "FROM service.service_issue i "
            "LEFT JOIN service.pm_occurrence o ON o.issue_id = i.id "
            "WHERE i.equipment_id = :q ORDER BY i.reported_at DESC",
            q=equipment_id,
        )
        from upp.web.team_maintenance import equipment_context

        return page(
            request,
            "team/equipment.html",
            d,
            **ctx,
            **equipment_context(d, e, today),
            e=e,
            history=history,
            today=today,
            problem=request.query_params.get("problem"),
        )


@router.post("/assets/equipment/{equipment_id}/retire")
async def retire_equipment(request: Request, equipment_id: uuid.UUID):
    back = f"/team/assets/equipment/{equipment_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _piece_or_404(d, equipment_id)
        why = (form.get("why") or "").strip()
        if len(why) < 3 or e["retired_at"] is not None:
            return go(back + "?problem=retire")
        d.value(
            "UPDATE inventory.equipment SET retired_at = clock_timestamp(), "
            "retired_why = :w WHERE id = :q RETURNING id",
            w=why,
            q=equipment_id,
        )
    return go(back, "equipment_retired")


@router.post("/requests/{issue_id}/equipment")
async def name_equipment(request: Request, issue_id: uuid.UUID):
    """Name the piece of equipment a request is about, or clear it."""
    with team_door(request) as d:
        form = await form_of(request, d)
        issue = d.row(
            "SELECT id, property_id FROM service.service_issue WHERE id = :i "
            "AND property_id = ANY(:p)",
            i=issue_id,
            p=d.team_properties,
        )
        if issue is None:
            raise HTTPException(404)
        raw = (form.get("equipment_id") or "").strip()
        try:
            piece = uuid.UUID(raw) if raw else None
        except ValueError:
            raise HTTPException(400) from None
        if piece is not None and not d.value(
            "SELECT 1 FROM inventory.equipment WHERE id = :q AND property_id = :p",
            q=piece,
            p=issue["property_id"],
        ):
            raise HTTPException(400)
        d.value(
            "UPDATE service.service_issue SET equipment_id = :q WHERE id = :i RETURNING id",
            q=piece,
            i=issue_id,
        )
    return go(f"/team/requests/{issue_id}", "noted")
