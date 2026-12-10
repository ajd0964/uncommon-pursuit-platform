"""Adding a property and editing its record (decision 0073; register F01.01, F01.02).

A property is an entity of kind property with a profile: its asset class, address,
jurisdiction and time zone. Adding one opens its entity and shortcode, its profile, the
adding team member's membership and roles at it (entity.open_property), and its books with
the standard chart, then opens the property so its units can be added next."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.config import is_production
from upp.db import set_context
from upp.ledger import unit_of_work
from upp.ledger.books import open_books
from upp.web.core import FLASHES, SCOPE_COOKIE, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_entities import _code
from upp.web.vocab import ASSET_CLASS_WORDS, ASSET_CLASSES

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "property_added": ("ok", "Property added, with its books. Add its units next."),
        "property_saved": ("ok", "Property record saved."),
    }
)

TIME_ZONES = (
    ("America/New_York", "Eastern"),
    ("America/Detroit", "Eastern (Michigan)"),
    ("America/Chicago", "Central"),
    ("America/Denver", "Mountain"),
    ("America/Phoenix", "Mountain (Arizona)"),
    ("America/Los_Angeles", "Pacific"),
    ("America/Anchorage", "Alaska"),
    ("Pacific/Honolulu", "Hawaii"),
    ("America/Puerto_Rico", "Atlantic"),
    ("America/Toronto", "Toronto"),
    ("America/Vancouver", "Vancouver"),
    ("America/Mexico_City", "Mexico City"),
    ("Europe/London", "London"),
    ("Europe/Paris", "Paris"),
    ("Asia/Yerevan", "Yerevan"),
)


def _profile_values(form: dict) -> dict:
    asset_class = form.get("asset_class", "")
    if asset_class not in ASSET_CLASS_WORDS:
        raise Refused("Choose the property's asset class.")
    country = (form.get("country") or "US").strip().upper()
    region = need(form, "region", "state or region", 3).upper()
    if len(country) != 2 or not country.isalpha():
        raise Refused("The country is its two-letter code, such as US.")
    if not region.isalnum():
        raise Refused("The state or region is its code, such as MI or ON.")
    tz = form.get("time_zone", "")
    if tz not in dict(TIME_ZONES):
        raise Refused("Choose the property's time zone.")
    return {
        "asset_class": asset_class,
        "address_line1": need(form, "address_line1", "street address"),
        "address_line2": text_of(form, "address_line2"),
        "locality": need(form, "locality", "city"),
        "region": region,
        "postal_code": need(form, "postal_code", "postal code", 12),
        "country": country,
        "jurisdiction": f"{country}-{region}",
        "time_zone": tz,
    }


def _new_page(request: Request, d, *, problem=None, f=None, status=200):
    resp = page(
        request,
        "team/property_new.html",
        d,
        **{**_base(d, "properties"), "scope": None},
        classes=ASSET_CLASSES,
        zones=TIME_ZONES,
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/properties/new")
def new_property(request: Request):
    with team_door(request) as d:
        return _new_page(request, d)


@router.post("/properties")
async def add_property(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            code = _code(form.get("shortcode"))
            legal = need(form, "legal_name", "legal name")
            values = _profile_values(form)
            formed = day_of(form, "formed_on", "formation date")
            with attempt(d):
                set_context(d.session, reason="initial assignment")
                new = d.value(
                    "SELECT entity.open_property(:c, :l, :dn, "
                    "CAST(:asset_class AS inventory.asset_class), :address_line1, "
                    ":address_line2, :locality, :region, :postal_code, :country, "
                    ":jurisdiction, :time_zone, :f)",
                    c=code,
                    l=legal,
                    dn=text_of(form, "display_name") or "",
                    f=formed,
                    **values,
                )
        except Refused as why:
            return _new_page(request, d, problem=str(why), f=form, status=422)
        name = text_of(form, "display_name") or legal
    # The books are opened by the ledger's own writer once the property exists.
    with unit_of_work(request.app.state.ledger) as ls:
        open_books(ls, new, name)
    resp = go("/team/sites", "property_added")
    resp.set_cookie(
        SCOPE_COOKIE, str(new), httponly=True, secure=is_production(), samesite="lax", path="/team"
    )
    return resp


def _profile_or_404(d, property_id: uuid.UUID) -> dict:
    row = d.row(
        "SELECT pp.*, pp.primary_asset_class::text AS asset_class, e.shortcode, e.legal_name, "
        "e.display_name, coalesce(e.display_name, e.legal_name) AS name FROM "
        "inventory.property_profile pp JOIN entity.entity e ON e.id = pp.entity_id "
        "WHERE pp.entity_id = :p AND pp.entity_id = ANY(:all)",
        p=property_id,
        all=d.all_properties,
    )
    if row is None:
        raise HTTPException(404, "No such property under your access.")
    return dict(row)


def _edit_page(request: Request, d, property_id, *, problem=None, f=None, status=200):
    p = _profile_or_404(d, property_id)
    resp = page(
        request,
        "team/property_edit.html",
        d,
        **{**_base(d, "properties"), "scope": None},
        p=p,
        classes=ASSET_CLASSES,
        zones=TIME_ZONES,
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/properties/{property_id}/edit")
def edit_property(request: Request, property_id: uuid.UUID):
    with team_door(request) as d:
        return _edit_page(request, d, property_id)


@router.post("/properties/{property_id}/edit")
async def save_property(request: Request, property_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        _profile_or_404(d, property_id)
        try:
            legal = need(form, "legal_name", "legal name")
            values = _profile_values(form)
            with attempt(d):
                d.value(
                    "UPDATE entity.entity SET legal_name = :l, display_name = :dn "
                    "WHERE id = :p RETURNING id",
                    l=legal,
                    dn=text_of(form, "display_name"),
                    p=property_id,
                )
                d.value(
                    "UPDATE inventory.property_profile SET primary_asset_class = "
                    "CAST(:asset_class AS inventory.asset_class), address_line1 = "
                    ":address_line1, address_line2 = :address_line2, locality = :locality, "
                    "region = :region, postal_code = :postal_code, country = :country, "
                    "jurisdiction = :jurisdiction, time_zone = :time_zone, "
                    "profile_updated_at = clock_timestamp() WHERE entity_id = :p "
                    "RETURNING entity_id",
                    p=property_id,
                    **values,
                )
        except Refused as why:
            return _edit_page(request, d, property_id, problem=str(why), f=form, status=422)
    return go(f"/team/properties/{property_id}/edit", "property_saved")
