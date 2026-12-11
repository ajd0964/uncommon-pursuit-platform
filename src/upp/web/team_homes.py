"""Homes: the register, adding a home, its record, and placing and moving it (decision 0076;
register F04.04, F04.05).

A manufactured home is an asset of its own: a serial number, HUD labels, a title and an
owner, its rooms, its colors and finishes, and a status on three tracks (condition, title,
ownership). It is placed on a home site for a span of dates and can move; the database holds
one home per site and one site per home on any day. Every choice that has a list is chosen
from it: years, sizes, states, sites, owners, room kinds, surfaces and statuses."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.conversion.rm_fields import EXTERIOR, SURFACE_WORDS
from upp.web import details
from upp.web.core import FLASHES, form_of, go, page, plainnum
from upp.web.entry import Refused, attempt, day_of, int_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.vocab import US_STATES

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "home_added": ("ok", "Home added."),
        "home_saved": ("ok", "Home saved."),
        "home_placed": ("ok", "Home placed on the site."),
        "home_moved_off": ("ok", "Home taken off its site. Its history stays on record."),
        "room_added": ("ok", "Room added."),
        "room_removed": ("ok", "Room taken off the plan."),
        "finish_saved": ("ok", "Color and finish saved."),
        "home_status_saved": ("ok", "Status recorded."),
    }
)

ROOM_KINDS = [
    ("bedroom", "Bedroom"),
    ("bathroom", "Bathroom"),
    ("kitchen", "Kitchen"),
    ("living", "Living Room"),
    ("dining", "Dining Room"),
    ("family", "Family Room"),
    ("den", "Den"),
    ("media", "Media Room"),
    ("laundry", "Laundry"),
    ("utility", "Utility Room"),
    ("storage", "Storage"),
    ("porch", "Porch or Deck"),
    ("addition", "Addition"),
    ("other", "Other"),
]
# The usual statuses on each track; any status already used at the property is offered too
# (ruling held for veto: these lists).
STATUSES = {
    "condition": [
        "Occupied",
        "Vacant, ready",
        "Vacant, needs rehab",
        "In rehab",
        "For sale",
        "Sale pending",
        "Sold",
        "Removed from community",
    ],
    "title": [
        "Title in hand",
        "Title applied for",
        "Title with lender",
        "Title lost, replacement ordered",
        "Abandoned, title process open",
    ],
    "ownership": [
        "Community-owned",
        "Resident-owned",
        "Lender-owned",
        "Dealer-owned",
        "Investor-owned",
    ],
}
TRACKS = [("condition", "Condition"), ("title", "Title"), ("ownership", "Ownership")]
WIDTHS = ["8", "10", "12", "14", "16", "18", "20", "24", "26", "28", "30", "32"]
BEDROOMS = [(str(n), str(n)) for n in range(0, 7)]
BATHS = [(b, b) for b in ("1", "1.5", "2", "2.5", "3", "3.5", "4")]

HOMES_SQL = """
SELECT h.id, h.serial_number, h.manufacturer, h.model_name, h.model_year, h.width_ft,
       h.length_ft, h.square_feet, h.bedrooms, h.bathrooms, h.asset_tag, h.created_at,
       cur.lot_id, cur.since, s.code AS site, s.property_id,
       h.owner_entity_id, h.owner_party_id,
       coalesce(oe.display_name, oe.legal_name,
                op.organization_name, concat_ws(' ', op.given_name, op.family_name)) AS owner,
       (SELECT st.status FROM inventory.home_status st WHERE st.home_id = h.id
          AND st.track = 'condition' AND upper_inf(st.during) ORDER BY lower(st.during) DESC
          LIMIT 1) AS condition
  FROM inventory.home h
  LEFT JOIN LATERAL (SELECT hp.lot_id, lower(hp.valid) AS since FROM inventory.home_placement hp
                      WHERE hp.home_id = h.id AND hp.valid @> current_date LIMIT 1) cur ON true
  LEFT JOIN inventory.space s ON s.id = cur.lot_id
  LEFT JOIN entity.entity oe ON oe.id = h.owner_entity_id
  LEFT JOIN identity.party op ON op.id = h.owner_party_id
 WHERE (s.property_id = ANY(:p) OR h.registered_entity_id = ANY(:p)
        OR h.owner_entity_id = ANY(:p))
"""


def _prop(d) -> dict:
    from upp.web.team import properties

    props = properties(d)
    if not props:
        raise HTTPException(404, "Choose a property first.")
    return props[0]


def _years() -> list[tuple[str, str]]:
    top = date.today().year + 1
    return [(str(y), str(y)) for y in range(top, 1949, -1)]


def _vacant_sites(d, include: uuid.UUID | None = None) -> list[tuple]:
    return [
        (r["id"], r["code"])
        for r in d.rows(
            "SELECT s.id, s.code FROM inventory.space s WHERE s.property_id = ANY(:p) "
            "AND s.space_type = 'lot' AND s.retired_at IS NULL AND (s.id = :inc OR NOT EXISTS "
            "(SELECT 1 FROM inventory.home_placement hp WHERE hp.lot_id = s.id "
            "AND hp.valid @> current_date)) ORDER BY s.code",
            p=d.team_properties,
            inc=include,
        )
    ]


def _owners(d) -> list[tuple[str, str]]:
    """The community's own entities first, then the residents of record here."""
    out = [
        (f"e:{r['id']}", f"{r['name']} (the community)")
        for r in d.rows(
            "SELECT id, coalesce(display_name, legal_name) AS name FROM entity.entity "
            "WHERE id = ANY(:p) ORDER BY 2",
            p=d.team_properties,
        )
    ]
    out += [
        (f"p:{r['id']}", r["name"])
        for r in d.rows(
            "SELECT DISTINCT p.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name FROM agreement.agreement a JOIN agreement.agreement_party "
            "ap ON ap.agreement_id = a.id AND ap.role = 'lessee' JOIN identity.party p ON "
            "p.id = ap.party_id WHERE a.property_id = ANY(:p) AND a.status IN ('active', "
            "'notice_given', 'pending_signature', 'draft') ORDER BY 2",
            p=d.team_properties,
        )
    ]
    return out


def _manufacturers(d) -> list[tuple[str, str]]:
    names = [
        r["manufacturer"]
        for r in d.rows(
            "SELECT DISTINCT h.manufacturer FROM inventory.home h WHERE h.manufacturer IS NOT "
            "NULL ORDER BY 1"
        )
    ]
    return [(n, n) for n in names]


def picked(form: dict, name: str, limit: int = 120) -> str | None:
    """A value chosen from a list, or a new one typed beside the list."""
    new = (form.get(f"{name}__new") or "").strip()[:limit]
    return new or text_of(form, name, limit)


def _num(form: dict, key: str, what: str, lo: float, hi: float):
    raw = (form.get(key) or "").replace(",", "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        raise Refused(f"The {what} must be a number.") from None
    if not lo <= v <= hi:
        raise Refused(f"The {what} must be from {lo:g} to {hi:g}.")
    return v


def _home_values(d, form: dict) -> dict:
    owner = form.get("owner") or ""
    owner_entity = owner_party = None
    if owner:
        kind, _, oid = owner.partition(":")
        if (kind, oid) and owner not in dict(_owners(d)):
            raise Refused("Choose the owner from the list.")
        if kind == "e":
            owner_entity = uuid.UUID(oid)
        elif kind == "p":
            owner_party = uuid.UUID(oid)
    state = text_of(form, "title_state", 2)
    if state and state not in dict(US_STATES):
        raise Refused("Choose the title state from the list.")
    labels = [x.strip().upper() for x in (form.get("hud_labels") or "").split(",") if x.strip()]
    serial = text_of(form, "serial_number", 60)
    asset_tag = text_of(form, "asset_tag", 40)
    if not (serial or asset_tag):
        raise Refused("Please give the serial number, or an asset tag if it is not known yet.")
    return {
        "serial": serial,
        "labels": labels,
        "manufacturer": picked(form, "manufacturer"),
        "model_name": text_of(form, "model_name", 80),
        "model_number": text_of(form, "model_number", 40),
        "model_year": int_of(form, "model_year", "model year", 1900, 2200),
        "manufactured_on": day_of(form, "manufactured_on", "date it was built"),
        "width": _num(form, "width_ft", "width", 6, 40),
        "length": _num(form, "length_ft", "length", 20, 120),
        "sqft": int_of(form, "square_feet", "square footage", 1, 10000),
        "bedrooms": int_of(form, "bedrooms", "bedroom count", 0, 20),
        "bathrooms": _num(form, "bathrooms", "bath count", 0, 20),
        "asset_tag": asset_tag,
        "title_number": text_of(form, "title_number", 40),
        "title_state": state,
        "owner_entity": owner_entity,
        "owner_party": owner_party,
    }


def _form_page(request, d, *, home=None, problem=None, f=None, status=200, site=None):
    _prop(d)  # a property is chosen first
    resp = page(
        request,
        "team/home_form.html",
        d,
        **_base(d, "sites"),
        home=home,
        years=_years(),
        widths=[(w, w) for w in WIDTHS],
        bedrooms=BEDROOMS,
        baths=BATHS,
        states=US_STATES,
        owners=_owners(d),
        manufacturers=_manufacturers(d),
        sites=_vacant_sites(d),
        site=site,
        today=date.today().isoformat(),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/homes")
def homes(request: Request, show: str = "all", q: str = ""):
    with team_door(request) as d:
        rows = [
            dict(r)
            for r in d.rows(
                HOMES_SQL + " ORDER BY s.code NULLS LAST, h.serial_number", p=d.team_properties
            )
        ]
        counts = {
            "all": len(rows),
            "placed": sum(1 for r in rows if r["lot_id"]),
            "unplaced": sum(1 for r in rows if not r["lot_id"]),
            "community": sum(1 for r in rows if r["owner_entity_id"]),
            "resident": sum(1 for r in rows if r["owner_party_id"]),
        }
        keep = {
            "placed": lambda r: r["lot_id"],
            "unplaced": lambda r: not r["lot_id"],
            "community": lambda r: r["owner_entity_id"],
            "resident": lambda r: r["owner_party_id"],
        }.get(show)
        if keep:
            rows = [r for r in rows if keep(r)]
        needle = q.strip().lower()
        if needle:
            rows = [
                r
                for r in rows
                if needle
                in " ".join(
                    str(r[k] or "")
                    for k in (
                        "serial_number",
                        "site",
                        "manufacturer",
                        "model_name",
                        "owner",
                        "asset_tag",
                    )
                ).lower()
            ]
        labels = details.labels_for(d, "home", [r["id"] for r in rows])
        return page(
            request,
            "team/homes.html",
            d,
            **_base(d, "sites"),
            rows=rows,
            labels=labels,
            counts=counts,
            show=show,
            q=q,
        )


@router.get("/homes/new")
def new_home(request: Request, site: uuid.UUID | None = None):
    with team_door(request) as d:
        return _form_page(request, d, site=site, f={"site_id": str(site) if site else ""})


@router.post("/homes")
async def add_home(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            v = _home_values(d, form)
            site = form.get("site_id") or None
            since = day_of(form, "since", "date it was placed") or date.today()
            if site and site not in {str(s) for s, _ in _vacant_sites(d)}:
                raise Refused("Choose a vacant home site from the list.")
            with attempt(d):
                hid = d.value(
                    "INSERT INTO inventory.home (serial_number, hud_labels, manufacturer, "
                    "model_name, model_number, model_year, manufactured_on, width_ft, length_ft, "
                    "square_feet, bedrooms, bathrooms, asset_tag, title_number, title_state, "
                    "owner_entity_id, owner_party_id, registered_entity_id) VALUES (:serial, "
                    ":labels, :manufacturer, :model_name, :model_number, :model_year, "
                    ":manufactured_on, :width, :length, :sqft, :bedrooms, :bathrooms, :asset_tag, "
                    ":title_number, :title_state, :owner_entity, :owner_party, :reg) RETURNING id",
                    reg=prop["id"],
                    **v,
                )
                if site:
                    d.session.execute(
                        text(
                            "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
                            "VALUES (:h, :l, daterange(:s, NULL))"
                        ),
                        {"h": hid, "l": site, "s": since},
                    )
        except Refused as why:
            return _form_page(request, d, problem=str(why), f=form, status=422)
        return go(f"/team/homes/{hid}", "home_added")


def _home_or_404(d, home_id: uuid.UUID) -> dict:
    row = d.row(HOMES_SQL + " AND h.id = :h", p=d.team_properties, h=home_id)
    if row is None:
        raise HTTPException(404, "No such home under your access.")
    home = dict(d.row("SELECT h.* FROM inventory.home h WHERE h.id = :h", h=home_id))
    home.update(dict(row))
    return home


@router.get("/homes/{home_id}")
def home_detail(request: Request, home_id: uuid.UUID):
    with team_door(request) as d:
        return _detail_page(request, d, home_id)


def _detail_page(request, d, home_id, *, problem=None, status=200):
    home = _home_or_404(d, home_id)
    placements = d.rows(
        "SELECT hp.id, s.id AS site_id, s.code, lower(hp.valid) AS since, "
        "upper(hp.valid) - 1 AS until FROM inventory.home_placement hp JOIN inventory.space s "
        "ON s.id = hp.lot_id WHERE hp.home_id = :h ORDER BY lower(hp.valid) DESC",
        h=home_id,
    )
    rooms = d.rows(
        "SELECT id, name, kind, length_ft, width_ft, area_sqft FROM inventory.home_room "
        "WHERE home_id = :h AND removed_at IS NULL ORDER BY position, name",
        h=home_id,
    )
    current = {
        r["surface"]: r
        for r in d.rows(
            "SELECT surface, color, material, rating, quantity FROM inventory.home_finish "
            "WHERE home_id = :h AND superseded_at IS NULL",
            h=home_id,
        )
    }
    used = d.rows("SELECT DISTINCT surface, color, material FROM inventory.home_finish")
    colors = sorted({r["color"] for r in used if r["color"]})
    materials = sorted({r["material"] for r in used if r["material"]})
    hstatus = details.statuses(d, "home_status", "home_id", home_id)
    seen = {
        t: sorted(
            {
                r["status"]
                for r in d.rows(
                    "SELECT DISTINCT status FROM inventory.home_status WHERE track = :t", t=t
                )
            }
        )
        for t, _ in TRACKS
    }
    status_choices = {
        t: [(s, s) for s in dict.fromkeys([*STATUSES[t], *seen[t]])] for t, _ in TRACKS
    }
    resp = page(
        request,
        "team/home.html",
        d,
        **_base(d, "sites"),
        h=home,
        placements=placements,
        rooms=rooms,
        room_kinds=ROOM_KINDS,
        room_words=dict(ROOM_KINDS),
        surfaces=[(k, v) for k, v in SURFACE_WORDS.items()],
        exterior=EXTERIOR,
        finishes=current,
        colors=[(c, c) for c in colors],
        materials=[(m, m) for m in materials],
        status=hstatus,
        tracks=TRACKS,
        status_choices=status_choices,
        sites=_vacant_sites(d),
        labels=details.labels_for(d, "home", [home_id]).get(home_id, []),
        today=date.today().isoformat(),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/homes/{home_id}/edit")
def edit_home(request: Request, home_id: uuid.UUID):
    with team_door(request) as d:
        home = _home_or_404(d, home_id)
        f = {
            **{k: home[k] for k in home},
            "hud_labels": ", ".join(home["hud_labels"] or []),
            "owner": f"e:{home['owner_entity_id']}"
            if home["owner_entity_id"]
            else f"p:{home['owner_party_id']}"
            if home["owner_party_id"]
            else "",
        }
        for k in ("width_ft", "length_ft", "bathrooms"):
            if f.get(k) is not None:
                f[k] = plainnum(f[k])
        return _form_page(request, d, home=home, f=f)


@router.post("/homes/{home_id}/edit")
async def save_home(request: Request, home_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        home = _home_or_404(d, home_id)
        try:
            v = _home_values(d, form)
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE inventory.home SET serial_number = :serial, hud_labels = "
                        ":labels, manufacturer = :manufacturer, model_name = :model_name, "
                        "model_number = :model_number, model_year = :model_year, "
                        "manufactured_on = :manufactured_on, width_ft = :width, length_ft = "
                        ":length, square_feet = :sqft, bedrooms = :bedrooms, bathrooms = "
                        ":bathrooms, asset_tag = :asset_tag, title_number = :title_number, "
                        "title_state = :title_state, owner_entity_id = :owner_entity, "
                        "owner_party_id = :owner_party WHERE id = :h"
                    ),
                    {"h": home_id, **v},
                )
        except Refused as why:
            return _form_page(request, d, home=home, problem=str(why), f=form, status=422)
        return go(f"/team/homes/{home_id}", "home_saved")


@router.post("/homes/{home_id}/place")
async def place_home(request: Request, home_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        home = _home_or_404(d, home_id)
        try:
            if home["lot_id"]:
                raise Refused("Take the home off its current site first.")
            site = form.get("site_id") or ""
            if site not in {str(s) for s, _ in _vacant_sites(d)}:
                raise Refused("Choose a vacant home site from the list.")
            since = day_of(form, "since", "date it was placed", required=True)
            with attempt(d):
                d.session.execute(
                    text(
                        "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
                        "VALUES (:h, :l, daterange(:s, NULL))"
                    ),
                    {"h": home_id, "l": site, "s": since},
                )
        except Refused as why:
            return _detail_page(request, d, home_id, problem=str(why), status=422)
        return go(f"/team/homes/{home_id}", "home_placed")


@router.post("/homes/{home_id}/move-off")
async def move_off(request: Request, home_id: uuid.UUID):
    """Take the home off its site as of a date: the placement's range closes, never deleted."""
    with team_door(request) as d:
        form = await form_of(request, d)
        home = _home_or_404(d, home_id)
        if not home["lot_id"]:
            return go(f"/team/homes/{home_id}", None)
        last = day_of(form, "last_day", "last day on the site") or date.today()
        with attempt(d):
            d.session.execute(
                text(
                    "UPDATE inventory.home_placement SET valid = daterange(lower(valid), :u) "
                    "WHERE home_id = :h AND valid @> current_date"
                ),
                {"h": home_id, "u": last + timedelta(days=1)},
            )
        return go(f"/team/homes/{home_id}", "home_moved_off")


@router.post("/homes/{home_id}/rooms")
async def add_room(request: Request, home_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        _home_or_404(d, home_id)
        try:
            kind = form.get("kind", "")
            if kind not in dict(ROOM_KINDS):
                raise Refused("Choose the kind of room.")
            name = text_of(form, "name", 60) or dict(ROOM_KINDS)[kind]
            length = _num(form, "length_ft", "length", 1, 200)
            width = _num(form, "width_ft", "width", 1, 200)
            if not (length and width):
                raise Refused("Please give the room's length and width in feet.")
            with attempt(d):
                d.session.execute(
                    text(
                        "INSERT INTO inventory.home_room (home_id, name, kind, length_ft, "
                        "width_ft, position) VALUES (:h, :n, :k, :l, :w, (SELECT "
                        "coalesce(max(position), 0) + 1 FROM inventory.home_room WHERE "
                        "home_id = :h))"
                    ),
                    {"h": home_id, "n": name, "k": kind, "l": length, "w": width},
                )
        except Refused as why:
            return _detail_page(request, d, home_id, problem=str(why), status=422)
        return go(f"/team/homes/{home_id}#rooms", "room_added")


@router.post("/homes/{home_id}/rooms/{room_id}/remove")
async def remove_room(request: Request, home_id: uuid.UUID, room_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _home_or_404(d, home_id)
        with attempt(d):
            d.session.execute(
                text(
                    "UPDATE inventory.home_room SET removed_at = clock_timestamp() "
                    "WHERE id = :r AND home_id = :h AND removed_at IS NULL"
                ),
                {"r": room_id, "h": home_id},
            )
        return go(f"/team/homes/{home_id}#rooms", "room_removed")


@router.post("/homes/{home_id}/finishes")
async def set_finish(request: Request, home_id: uuid.UUID):
    """Record a surface's color and finish; the one it replaces stays on record."""
    with team_door(request) as d:
        form = await form_of(request, d)
        _home_or_404(d, home_id)
        try:
            surface = form.get("surface", "")
            if surface not in SURFACE_WORDS:
                raise Refused("Choose the surface.")
            color = picked(form, "color", 60)
            material = picked(form, "material", 60)
            quantity = int_of(form, "quantity", "count", 0, 200)
            rating = text_of(form, "rating", 40)
            if not any((color, material, quantity, rating)):
                raise Refused("Give a color, material, rating or count for the surface.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE inventory.home_finish SET superseded_at = clock_timestamp() "
                        "WHERE home_id = :h AND surface = :s AND superseded_at IS NULL"
                    ),
                    {"h": home_id, "s": surface},
                )
                d.session.execute(
                    text(
                        "INSERT INTO inventory.home_finish (home_id, surface, color, material, "
                        "rating, quantity) VALUES (:h, :s, :c, :m, :r, :q)"
                    ),
                    {
                        "h": home_id,
                        "s": surface,
                        "c": color,
                        "m": material,
                        "r": rating,
                        "q": quantity,
                    },
                )
        except Refused as why:
            return _detail_page(request, d, home_id, problem=str(why), status=422)
        return go(f"/team/homes/{home_id}#finishes", "finish_saved")


@router.post("/homes/{home_id}/status")
async def set_status(request: Request, home_id: uuid.UUID):
    """A new status on a track from a date; the one before it ends the day before."""
    with team_door(request) as d:
        form = await form_of(request, d)
        _home_or_404(d, home_id)
        try:
            track = form.get("track", "")
            if track not in dict(TRACKS):
                raise Refused("Choose the track: condition, title or ownership.")
            status = need(form, "status", "status", 80)
            since = day_of(form, "since", "date it took effect") or date.today()
            note = text_of(form, "note", 400)
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE inventory.home_status SET during = daterange(lower(during), "
                        ":s) WHERE home_id = :h AND track = :t AND upper_inf(during) AND "
                        "lower(during) < :s"
                    ),
                    {"h": home_id, "t": track, "s": since},
                )
                d.session.execute(
                    text(
                        "INSERT INTO inventory.home_status (home_id, track, status, during, "
                        "note) VALUES (:h, :t, :st, daterange(:s, NULL), :n)"
                    ),
                    {"h": home_id, "t": track, "st": status, "s": since, "n": note},
                )
        except Refused as why:
            return _detail_page(request, d, home_id, problem=str(why), status=422)
        return go(f"/team/homes/{home_id}#status", "home_status_saved")
