"""Entities, shortcodes and ownership, and owners (decision 0076; register F01.02, F01.03).

Every enterprise, fund, SPE, management company, property and individual is an entity with
a shortcode of up to four characters the user sets. Documents, exports and reports file
under it. A shortcode is never reused: changing one retires the old code with a reason, and
the history stays on the entity. Ownership is effective-dated: a sale closes one holding
and opens another, so the tree on any date can be read back.

The entity register is the enterprise's own list, not personal data, so it is read whole;
adding and changing entities is Entities And Shortcodes (admin.entities). Owners are added
from the Owners screen (portfolio.owners): an owning entity and its share of a property."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.db import set_context
from upp.entity.service import InvalidShortcode, normalise_shortcode
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.vocab import ASSET_CLASS_WORDS

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "entity_added": ("ok", "Entity added to the register."),
        "entity_saved": ("ok", "Entity saved."),
        "shortcode_changed": ("ok", "Shortcode changed. The old code is retired and kept."),
        "ownership_added": ("ok", "Ownership recorded."),
        "ownership_ended": ("ok", "Ownership ended on that date."),
        "owner_added": ("ok", "Owner recorded."),
    }
)

KINDS = (
    ("enterprise", "Enterprise"),
    ("fund", "Fund"),
    ("spe", "Single-Purpose Entity"),
    ("management_company", "Management Company"),
    ("property", "Property"),
    ("individual", "Individual"),
    ("other", "Other"),
)
KIND_WORDS = dict(KINDS)
# A property is opened from the Properties screen, with its address and asset class.
ADDABLE_KINDS = tuple(k for k in KINDS if k[0] != "property")

ENTITIES_SQL = """
SELECT e.id, e.shortcode, e.legal_name, e.display_name, e.kind::text AS kind, e.formed_on,
       e.dissolved_on, e.created_at,
       coalesce(e.display_name, e.legal_name) AS name,
       pp.primary_asset_class::text AS asset_class,
       (SELECT count(*) FROM entity.ownership o WHERE o.parent_id = e.id
           AND o.valid @> current_date) AS owns,
       (SELECT count(*) FROM entity.ownership o WHERE o.child_id = e.id
           AND o.valid @> current_date) AS owned_by,
       (SELECT count(*) FROM entity.shortcode_assignment a WHERE a.entity_id = e.id) AS codes
  FROM entity.entity e
  LEFT JOIN inventory.property_profile pp ON pp.entity_id = e.id
"""


def _percentage(raw: str | None) -> Decimal:
    try:
        value = Decimal((raw or "").replace("%", "").strip())
    except InvalidOperation:
        raise Refused("The share must be a percentage, such as 100 or 37.5.") from None
    if not Decimal(0) < value <= Decimal(100):
        raise Refused("The share must be more than 0 and at most 100 percent.")
    return value.quantize(Decimal("0.000001"))


def _code(raw: str | None) -> str:
    try:
        return normalise_shortcode(raw or "")
    except InvalidShortcode:
        raise Refused(
            "A shortcode is 1 to 4 letters and digits, beginning with a letter, such as KBX."
        ) from None


def _entity_or_404(d, entity_id: uuid.UUID) -> dict:
    row = d.row(ENTITIES_SQL + " WHERE e.id = :e", e=entity_id)
    if row is None:
        raise HTTPException(404, "No such entity.")
    return dict(row)


def _options(d, exclude: uuid.UUID | None = None) -> list[tuple]:
    return [
        (r["id"], f"{r['shortcode']} · {r['name']}")
        for r in d.rows(
            "SELECT id, shortcode, coalesce(display_name, legal_name) AS name "
            "FROM entity.entity WHERE dissolved_on IS NULL ORDER BY shortcode"
        )
        if r["id"] != exclude
    ]


# The register ------------------------------------------------------------------------------


def _list(request: Request, d, *, problem=None, f=None, status=200, kind="", q=""):
    rows = [dict(r) for r in d.rows(ENTITIES_SQL + " ORDER BY e.shortcode")]
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k, _ in KINDS}
    shown = [r for r in rows if not kind or r["kind"] == kind]
    needle = q.strip().casefold()
    if needle:
        shown = [
            r
            for r in shown
            if needle in r["shortcode"].casefold()
            or needle in r["legal_name"].casefold()
            or needle in (r["display_name"] or "").casefold()
        ]
    resp = page(
        request,
        "team/entities.html",
        d,
        **{**_base(d, "entities"), "scope": None},
        rows=shown,
        total=len(rows),
        counts=counts,
        kinds=KINDS,
        kind_words=KIND_WORDS,
        addable=ADDABLE_KINDS,
        class_words=ASSET_CLASS_WORDS,
        kind=kind,
        q=q,
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/entities")
def entities_page(request: Request, kind: str = "", q: str = ""):
    kind = kind if kind in KIND_WORDS else ""
    with team_door(request) as d:
        return _list(request, d, kind=kind, q=q)


@router.post("/entities")
async def add_entity(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            code = _code(form.get("shortcode"))
            legal = need(form, "legal_name", "legal name")
            kind = form.get("kind", "")
            if kind not in dict(ADDABLE_KINDS):
                raise Refused("Choose what kind of entity this is.")
            formed = day_of(form, "formed_on", "formation date")
            with attempt(d):
                set_context(d.session, reason="initial assignment")
                new = d.value(
                    "INSERT INTO entity.entity (shortcode, legal_name, display_name, kind, "
                    "formed_on) VALUES (:c, :l, :dn, CAST(:k AS entity.entity_kind), :f) "
                    "RETURNING id",
                    c=code,
                    l=legal,
                    dn=text_of(form, "display_name"),
                    k=kind,
                    f=formed,
                )
        except Refused as why:
            return _list(request, d, problem=str(why), f=form, status=422)
    return go(f"/team/entities/{new}", "entity_added")


# One entity ----------------------------------------------------------------------------------


def _detail(request: Request, d, entity_id: uuid.UUID, *, problem=None, f=None, status=200):
    e = _entity_or_404(d, entity_id)
    holders = d.rows(
        "SELECT o.id, o.parent_id AS other_id, o.percentage, lower(o.valid) AS since, "
        "upper(o.valid) AS until, o.note, p.shortcode, coalesce(p.display_name, p.legal_name) "
        "AS name, p.kind::text AS kind FROM entity.ownership o JOIN entity.entity p "
        "ON p.id = o.parent_id WHERE o.child_id = :e ORDER BY upper_inf(o.valid) DESC, "
        "lower(o.valid) DESC",
        e=entity_id,
    )
    holdings = d.rows(
        "SELECT o.id, o.child_id AS other_id, o.percentage, lower(o.valid) AS since, "
        "upper(o.valid) AS until, o.note, c.shortcode, coalesce(c.display_name, c.legal_name) "
        "AS name, c.kind::text AS kind FROM entity.ownership o JOIN entity.entity c "
        "ON c.id = o.child_id WHERE o.parent_id = :e ORDER BY upper_inf(o.valid) DESC, "
        "lower(o.valid) DESC",
        e=entity_id,
    )
    codes = d.rows(
        "SELECT shortcode, assigned_at, assigned_by, reason, retired_at FROM "
        "entity.shortcode_assignment WHERE entity_id = :e ORDER BY assigned_at DESC",
        e=entity_id,
    )
    in_scope = entity_id in d.all_properties
    resp = page(
        request,
        "team/entity.html",
        d,
        **{**_base(d, "entities"), "scope": None},
        e=e,
        holders=holders,
        holdings=holdings,
        codes=codes,
        kind_words=KIND_WORDS,
        addable=ADDABLE_KINDS,
        class_words=ASSET_CLASS_WORDS,
        others=_options(d, exclude=entity_id),
        in_scope=in_scope,
        today=date.today(),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/entities/{entity_id}")
def entity_page(request: Request, entity_id: uuid.UUID):
    with team_door(request) as d:
        return _detail(request, d, entity_id)


@router.post("/entities/{entity_id}/edit")
async def edit_entity(request: Request, entity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _entity_or_404(d, entity_id)
        try:
            legal = need(form, "legal_name", "legal name")
            formed = day_of(form, "formed_on", "formation date")
            dissolved = day_of(form, "dissolved_on", "dissolution date")
            kind = form.get("kind") or e["kind"]
            if e["kind"] == "property":
                kind = "property"  # a property's kind follows its profile
            elif kind not in dict(ADDABLE_KINDS):
                raise Refused("Choose what kind of entity this is.")
            if formed and dissolved and dissolved < formed:
                raise Refused("An entity is dissolved on or after the day it was formed.")
            with attempt(d):
                d.value(
                    "UPDATE entity.entity SET legal_name = :l, display_name = :dn, "
                    "kind = CAST(:k AS entity.entity_kind), formed_on = :f, dissolved_on = :x "
                    "WHERE id = :e RETURNING id",
                    l=legal,
                    dn=text_of(form, "display_name"),
                    k=kind,
                    f=formed,
                    x=dissolved,
                    e=entity_id,
                )
        except Refused as why:
            return _detail(request, d, entity_id, problem=str(why), f=form, status=422)
    return go(f"/team/entities/{entity_id}", "entity_saved")


@router.post("/entities/{entity_id}/shortcode")
async def change_code(request: Request, entity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        e = _entity_or_404(d, entity_id)
        try:
            code = _code(form.get("shortcode"))
            why = need(form, "reason", "reason for the change", 500)
            if code == e["shortcode"]:
                raise Refused("That is already the entity's shortcode.")
            with attempt(d):
                set_context(d.session, reason=why)
                d.value(
                    "UPDATE entity.entity SET shortcode = :c WHERE id = :e RETURNING id",
                    c=code,
                    e=entity_id,
                )
        except Refused as why:
            return _detail(request, d, entity_id, problem=str(why), f=form, status=422)
    return go(f"/team/entities/{entity_id}", "shortcode_changed")


def _record_ownership(d, form: dict, *, parent, child) -> None:
    share = _percentage(form.get("percentage"))
    start = day_of(form, "since", "date the ownership began", required=True)
    if parent == child:
        raise Refused("An entity cannot own itself.")
    with attempt(d):
        d.value(
            "INSERT INTO entity.ownership (parent_id, child_id, percentage, valid, note) "
            "VALUES (:p, :c, :pct, daterange(:s, NULL), :n) RETURNING id",
            p=parent,
            c=child,
            pct=share,
            s=start,
            n=text_of(form, "note", 500),
        )
        # Totals and cycles are checked at commit; check them now so the reason returns here.
        d.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        d.session.execute(text("SET CONSTRAINTS ALL DEFERRED"))


@router.post("/entities/{entity_id}/ownership")
async def add_ownership(request: Request, entity_id: uuid.UUID):
    """This entity owns another, or is owned by another (`direction`)."""
    with team_door(request) as d:
        form = await form_of(request, d)
        _entity_or_404(d, entity_id)
        try:
            try:
                other = uuid.UUID(form.get("other") or "")
            except ValueError:
                raise Refused("Choose the other entity.") from None
            _entity_or_404(d, other)
            if form.get("direction") == "owns":
                _record_ownership(d, form, parent=entity_id, child=other)
            else:
                _record_ownership(d, form, parent=other, child=entity_id)
        except Refused as why:
            return _detail(request, d, entity_id, problem=str(why), f=form, status=422)
    return go(f"/team/entities/{entity_id}#ownership", "ownership_added")


@router.post("/entities/{entity_id}/ownership/{ownership_id}/end")
async def end_ownership(request: Request, entity_id: uuid.UUID, ownership_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        row = d.row(
            "SELECT id, lower(valid) AS since FROM entity.ownership WHERE id = :o "
            "AND (parent_id = :e OR child_id = :e) AND upper_inf(valid)",
            o=ownership_id,
            e=entity_id,
        )
        if row is None:
            raise HTTPException(404, "No such open ownership on this entity.")
        try:
            until = day_of(form, "until", "last day of the ownership", required=True)
            if until < row["since"]:
                raise Refused("Ownership ends on or after the day it began.")
            with attempt(d):
                d.value(
                    "UPDATE entity.ownership SET valid = daterange(lower(valid), :u) "
                    "WHERE id = :o RETURNING id",
                    u=date.fromordinal(until.toordinal() + 1),
                    o=ownership_id,
                )
        except Refused as why:
            return _detail(request, d, entity_id, problem=str(why), f=form, status=422)
    return go(f"/team/entities/{entity_id}#ownership", "ownership_ended")


# Owners ----------------------------------------------------------------------------------------


@router.post("/owners")
async def add_owner(request: Request):
    """An owner of one of the caller's properties: an entity already on the register, or a
    new one, and the share it holds from a date."""
    from upp.web.team_assets import owners_render

    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            try:
                prop = uuid.UUID(form.get("property_id") or "")
            except ValueError:
                raise Refused("Choose the property the owner holds.") from None
            if prop not in d.all_properties:
                raise Refused("Choose one of your properties.")
            existing = form.get("owner_id") or ""
            if existing:
                try:
                    owner = uuid.UUID(existing)
                except ValueError:
                    raise Refused("Choose the owner.") from None
                _entity_or_404(d, owner)
            else:
                code = _code(form.get("shortcode"))
                legal = need(form, "legal_name", "owner's legal name")
                kind = form.get("kind", "")
                if kind not in dict(ADDABLE_KINDS):
                    raise Refused("Choose what kind of entity the owner is.")
                with attempt(d):
                    set_context(d.session, reason="initial assignment")
                    owner = d.value(
                        "INSERT INTO entity.entity (shortcode, legal_name, kind) VALUES "
                        "(:c, :l, CAST(:k AS entity.entity_kind)) RETURNING id",
                        c=code,
                        l=legal,
                        k=kind,
                    )
            _record_ownership(d, form, parent=owner, child=prop)
        except Refused as why:
            return owners_render(request, d, problem=str(why), f=form, status=422)
    return go("/team/owners", "owner_added")
