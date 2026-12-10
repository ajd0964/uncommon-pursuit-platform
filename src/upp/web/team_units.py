"""Adding and editing units and unit types, for every asset class (decision 0076; register
F01.01, F04.06, F12.06).

A unit is a space: a home site, apartment, rental home, cottage, RV site, hotel room,
retail or office suite, or event space, and the structure that holds them (buildings,
phases, sections, floors) as one tree per property. A rentable unit has a unit type (the
floor plan, room type, lot class or suite type it is sold as) and the ways it may be
occupied: a lease, a lot lease, a commercial lease, a seasonal or nightly stay, an event.
A unit is retired, never deleted, and only when nothing holds it."""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, need, text_of
from upp.web.team import _base, team_door
from upp.web.vocab import (
    CLASS_SPACES,
    DEFAULT_MODES,
    MODE_WORDS,
    OCCUPANCY_MODES,
    RENTABLE,
    SPACE_TYPES,
    SPACE_WORDS,
    STRUCTURE,
    units_word,
)

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "unit_added": ("ok", "Unit added."),
        "unit_saved": ("ok", "Unit saved."),
        "unit_retired": ("ok", "Unit retired. Its history stays on the record."),
        "unit_type_added": ("ok", "Unit type added."),
        "unit_type_retired": ("ok", "Unit type retired."),
    }
)

TYPE_CODE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,15}$")


def _prop(d) -> dict:
    from upp.web.team import properties

    props = properties(d)
    if not props:
        raise HTTPException(404, "Choose a property first.")
    return props[0]


def _space_choices(asset_class: str) -> list[tuple[str, str]]:
    first = CLASS_SPACES.get(asset_class, ())
    rest = [k for k, *_ in SPACE_TYPES if k not in first]
    return [(k, SPACE_WORDS[k]) for k in (*first, *rest)]


def _categories(d, property_id) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT c.id, c.code, c.name, c.bedrooms, c.bathrooms, c.description, c.retired_at, "
            "(SELECT count(*) FROM inventory.space s WHERE s.category_id = c.id "
            " AND s.retired_at IS NULL) AS units, "
            "(SELECT count(*) FROM inventory.space s WHERE s.category_id = c.id "
            " AND s.retired_at IS NULL AND EXISTS (SELECT 1 FROM inventory.occupancy_claim oc "
            " WHERE oc.space_id = s.id AND oc.released_at IS NULL AND oc.during @> now())) "
            " AS occupied "
            "FROM inventory.space_category c WHERE c.property_id = :p ORDER BY c.name",
            p=property_id,
        )
    ]


def _parents(d, property_id, exclude=None) -> list[tuple]:
    return [
        (
            r["id"],
            f"{SPACE_WORDS[r['space_type']]} {r['code']}"
            + (f" · {r['name']}" if r["name"] else ""),
        )
        for r in d.rows(
            "SELECT id, code, name, space_type::text AS space_type FROM inventory.space "
            "WHERE property_id = :p AND NOT inventory.is_rentable(space_type) "
            "AND retired_at IS NULL ORDER BY space_type, code",
            p=property_id,
        )
        if r["id"] != exclude
    ]


def _unit_values(d, form: dict, property_id) -> dict:
    space_type = form.get("space_type", "")
    if space_type not in SPACE_WORDS:
        raise Refused("Choose what kind of unit this is.")
    code = need(form, "code", "unit number or code", 40)
    parent = form.get("parent_id") or None
    if parent:
        try:
            parent = uuid.UUID(parent)
        except ValueError:
            raise Refused("Choose the building or floor it is in.") from None
    values = {
        "space_type": space_type,
        "code": code,
        "name": text_of(form, "name", 120),
        "parent": parent,
        "category": None,
        "modes": [],
    }
    if space_type in STRUCTURE:
        return values
    modes = (
        [m for m in form.getlist("modes") if m in MODE_WORDS] if hasattr(form, "getlist") else []
    )
    if not modes:
        modes = list(DEFAULT_MODES.get(space_type, ()))
    values["modes"] = modes
    category = form.get("category_id") or ""
    if category:
        try:
            values["category"] = uuid.UUID(category)
        except ValueError:
            raise Refused("Choose the unit type.") from None
    else:
        # A new unit type typed in place, so a first unit never waits on another screen.
        new_name = text_of(form, "new_category_name", 80)
        if not new_name:
            raise Refused("Choose the unit type, or name a new one.")
        new_code = (
            text_of(form, "new_category_code", 16)
            or re.sub(r"[^A-Z0-9]+", "-", new_name.upper()).strip("-")
        )[:16]
        if not TYPE_CODE.match(new_code):
            raise Refused("A unit type code is letters, digits and dashes, such as 2BR-A.")
        values["category"] = d.value(
            "INSERT INTO inventory.space_category (property_id, code, name) VALUES (:p, :c, :n) "
            "RETURNING id",
            p=property_id,
            c=new_code,
            n=new_name,
        )
    return values


class _Form(dict):
    """A posted form that keeps every value of a repeated field (the occupancy modes)."""

    def __init__(self, raw):
        super().__init__({k: raw.get(k) for k in raw.keys()})
        self._multi = raw

    def getlist(self, key):
        return self._multi.getlist(key)


async def _form(request: Request, d) -> _Form:
    await form_of(request, d)  # origin and form token
    return _Form(await request.form())


# Units ----------------------------------------------------------------------------------------


def _unit_page(request, d, *, space=None, problem=None, f=None, status=200):
    prop = _prop(d)
    resp = page(
        request,
        "team/unit_form.html",
        d,
        **_base(d, "sites"),
        space=space,
        units_word=units_word(prop["asset_class"]),
        space_choices=_space_choices(prop["asset_class"]),
        default_type=(CLASS_SPACES.get(prop["asset_class"]) or ("lot",))[0],
        categories=[
            (c["id"], f"{c['name']} ({c['code']})")
            for c in _categories(d, prop["id"])
            if not c["retired_at"]
        ],
        parents=_parents(d, prop["id"], exclude=space["id"] if space else None),
        modes=OCCUPANCY_MODES,
        default_modes=DEFAULT_MODES,
        rentable=RENTABLE,
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/sites/new")
def new_unit(request: Request):
    with team_door(request) as d:
        return _unit_page(request, d)


@router.post("/sites")
async def add_unit(request: Request):
    with team_door(request) as d:
        form = await _form(request, d)
        prop = _prop(d)
        try:
            with attempt(d):
                v = _unit_values(d, form, prop["id"])
                new = d.value(
                    "INSERT INTO inventory.space (property_id, parent_id, space_type, code, name, "
                    "category_id, occupancy_modes) VALUES (:p, :parent, "
                    "CAST(:space_type AS inventory.space_type), :code, :name, :category, "
                    "CAST(:modes AS inventory.occupancy_mode[])) RETURNING id",
                    p=prop["id"],
                    **v,
                )
        except Refused as why:
            return _unit_page(request, d, problem=str(why), f=form, status=422)
        rentable = v["space_type"] in RENTABLE
    if form.get("again") == "yes":
        return go("/team/sites/new", "unit_added")
    return go(f"/team/sites/{new}" if rentable else "/team/sites", "unit_added")


def _space_or_404(d, space_id: uuid.UUID) -> dict:
    row = d.row(
        "SELECT s.*, s.space_type::text AS space_type, s.occupancy_modes::text[] AS modes "
        "FROM inventory.space s WHERE s.id = :s AND s.property_id = ANY(:p)",
        s=space_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such unit at this property.")
    return dict(row)


@router.get("/sites/{space_id}/edit")
def edit_unit(request: Request, space_id: uuid.UUID):
    with team_door(request) as d:
        return _unit_page(request, d, space=_space_or_404(d, space_id))


@router.post("/sites/{space_id}/edit")
async def save_unit(request: Request, space_id: uuid.UUID):
    with team_door(request) as d:
        form = await _form(request, d)
        space = _space_or_404(d, space_id)
        try:
            with attempt(d):
                v = _unit_values(d, form, space["property_id"])
                if (v["space_type"] in RENTABLE) != (space["space_type"] in RENTABLE):
                    raise Refused(
                        "A rentable unit stays rentable, and a building or floor stays one. "
                        "Retire it and add the other instead."
                    )
                d.value(
                    "UPDATE inventory.space SET parent_id = :parent, space_type = "
                    "CAST(:space_type AS inventory.space_type), code = :code, name = :name, "
                    "category_id = :category, occupancy_modes = "
                    "CAST(:modes AS inventory.occupancy_mode[]) WHERE id = :s RETURNING id",
                    s=space_id,
                    **v,
                )
        except Refused as why:
            return _unit_page(request, d, space=space, problem=str(why), f=form, status=422)
    return go(
        f"/team/sites/{space_id}" if space["space_type"] in RENTABLE else "/team/sites",
        "unit_saved",
    )


@router.post("/sites/{space_id}/retire")
async def retire_unit(request: Request, space_id: uuid.UUID):
    with team_door(request) as d:
        form = await _form(request, d)
        space = _space_or_404(d, space_id)
        try:
            held = d.value(
                "SELECT count(*) FROM inventory.occupancy_claim WHERE space_id = :s "
                "AND released_at IS NULL AND (upper(during) IS NULL OR upper(during) > now())",
                s=space_id,
            )
            if held:
                raise Refused("A lease, stay or hold still has this unit. End it first.")
            inside = d.value(
                "SELECT count(*) FROM inventory.space WHERE parent_id = :s AND retired_at IS NULL",
                s=space_id,
            )
            if inside:
                raise Refused("Units are still inside it. Move or retire them first.")
            with attempt(d):
                d.value(
                    "UPDATE inventory.space SET retired_at = clock_timestamp() WHERE id = :s "
                    "RETURNING id",
                    s=space_id,
                )
        except Refused as why:
            return _unit_page(request, d, space=space, problem=str(why), f=form, status=422)
    return go("/team/sites", "unit_retired")


# Unit types --------------------------------------------------------------------------------------


def _types_page(request, d, *, problem=None, f=None, status=200):
    prop = _prop(d)
    resp = page(
        request,
        "team/unit_types.html",
        d,
        **_base(d, "sites"),
        types=_categories(d, prop["id"]),
        units_word=units_word(prop["asset_class"]),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/unit-types")
def unit_types(request: Request):
    with team_door(request) as d:
        return _types_page(request, d)


@router.post("/unit-types")
async def add_unit_type(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            name = need(form, "name", "unit type's name", 80)
            code = (
                text_of(form, "code", 16) or re.sub(r"[^A-Z0-9]+", "-", name.upper()).strip("-")
            )[:16].upper()
            if not TYPE_CODE.match(code):
                raise Refused("A unit type code is letters, digits and dashes, such as 2BR-A.")
            with attempt(d):
                new = d.value(
                    "INSERT INTO inventory.space_category (property_id, code, name, description) "
                    "VALUES (:p, :c, :n, :ds) RETURNING id",
                    p=prop["id"],
                    c=code,
                    n=name,
                    ds=text_of(form, "description", 600),
                )
        except Refused as why:
            return _types_page(request, d, problem=str(why), f=form, status=422)
    return go(f"/team/unit-types/{new}", "unit_type_added")


@router.post("/unit-types/{type_id}/retire")
async def retire_unit_type(request: Request, type_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop(d)
        used = d.value(
            "SELECT count(*) FROM inventory.space WHERE category_id = :c AND retired_at IS NULL",
            c=type_id,
        )
        if used:
            return _types_page(
                request,
                d,
                problem="Units still use this type. Change their type first.",
                status=422,
            )
        done = d.value(
            "UPDATE inventory.space_category SET retired_at = clock_timestamp() WHERE id = :c "
            "AND property_id = :p AND retired_at IS NULL RETURNING id",
            c=type_id,
            p=prop["id"],
        )
        if done is None:
            raise HTTPException(404, "No such unit type here.")
    return go("/team/unit-types", "unit_type_retired")
