"""More Details on every record, and the custom field register (decision 0076; register
F01.02 and every function whose record carries a Rent Manager field without a column).

Each record's screen links to its More Details page at `<record path>/more`, so the record's
own guard governs who may read and change it: a household's details need the household
rights, a vendor's the vendor rights. The page shows every standard and custom field the
record type carries at the property, grouped in sections, each entered from a list wherever a
list exists (Ara 2026-12-10). The register at /team/admin/fields adds a property's own
fields, renames and regroups any field, edits a list's choices, and retires a field."""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text
from starlette.datastructures import FormData

from upp.fields import service as fields
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "more_details_saved": ("ok", "More details saved."),
        "details_unchanged": ("ok", "Nothing had changed."),
        "field_added": ("ok", "Field added."),
        "field_saved": ("ok", "Field saved."),
        "field_retired": ("ok", "Field retired. Its saved values stay on record."),
    }
)

LEDGER_NS = uuid.UUID("6f0e6a52-6c1d-4f4e-9a55-0d6b2a7c1e74")
LONG_WORDS = re.compile(
    r"Notes?|Description|Wording|Guidelines|Instructions|Disclaimer|"
    r"Calculation|Comment",
    re.I,
)


def ledger_record(kind: str, number: int) -> uuid.UUID:
    """A stable record id for a ledger account or transaction, whose own ids are numbers."""
    return uuid.uuid5(LEDGER_NS, f"{kind}:{number}")


def _scoped(d) -> uuid.UUID:
    if not d.team_properties:
        raise HTTPException(404, "Choose a property first.")
    return d.team_properties[0]


def _need(row, what: str) -> dict:
    if row is None:
        raise HTTPException(404, f"No such {what} under your access.")
    return dict(row)


# Each loader returns the record's property, its title, where it lives, and its eyebrow.
def _property(d, rid):
    r = _need(
        d.row(
            "SELECT e.id, coalesce(e.display_name, e.legal_name) AS name FROM entity.entity e "
            "JOIN inventory.property_profile pp ON pp.entity_id = e.id WHERE e.id = :i "
            "AND e.id = ANY(:all)",
            i=rid,
            all=d.all_properties,
        ),
        "property",
    )
    return r["id"], r["name"], f"/team/properties/{rid}/edit", "Community"


def _space(d, rid):
    r = _need(
        d.row(
            "SELECT property_id, code FROM inventory.space WHERE id = :i AND property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "unit",
    )
    return r["property_id"], r["code"], f"/team/sites/{rid}", "Unit"


def _category(d, rid):
    r = _need(
        d.row(
            "SELECT property_id, name FROM inventory.space_category WHERE id = :i AND "
            "property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "unit type",
    )
    return r["property_id"], r["name"], f"/team/unit-types/{rid}", "Unit Type"


def _home(d, rid):
    r = _need(
        d.row(
            "SELECT coalesce((SELECT s.property_id FROM inventory.home_placement hp JOIN "
            "inventory.space s ON s.id = hp.lot_id WHERE hp.home_id = h.id AND hp.valid @> "
            "current_date), h.registered_entity_id, h.owner_entity_id) AS property_id, "
            "coalesce(h.serial_number, h.asset_tag, 'Home') AS name FROM inventory.home h "
            "WHERE h.id = :i",
            i=rid,
        ),
        "home",
    )
    pid = r["property_id"] if r["property_id"] in d.all_properties else _scoped(d)
    return pid, r["name"], f"/team/homes/{rid}", "Home"


def _agreement(d, rid):
    r = _need(
        d.row(
            "SELECT property_id, reference FROM agreement.agreement WHERE id = :i AND "
            "property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "household",
    )
    return r["property_id"], r["reference"], f"/team/residents/{rid}", "Household and Lease"


def _vendor(d, rid):
    r = _need(
        d.row(
            "SELECT p.organization_name AS name FROM service.vendor v JOIN identity.party p "
            "ON p.id = v.party_id WHERE v.id = :i",
            i=rid,
        ),
        "vendor",
    )
    return _scoped(d), r["name"], f"/team/vendors/{rid}", "Vendor"


def _prospect(d, rid):
    r = _need(
        d.row(
            "SELECT pr.property_id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name FROM leasing.prospect pr JOIN identity.party p ON p.id = "
            "pr.party_id WHERE pr.id = :i AND pr.property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "prospect",
    )
    return r["property_id"], r["name"], f"/team/prospects/{rid}", "Prospect"


def _entity(d, rid):
    r = _need(
        d.row(
            "SELECT coalesce(display_name, legal_name) AS name FROM entity.entity WHERE id = :i",
            i=rid,
        ),
        "entity",
    )
    return _scoped(d), r["name"], f"/team/entities/{rid}", "Entity and Owner"


def _issue(d, rid):
    r = _need(
        d.row(
            "SELECT property_id, summary FROM service.service_issue WHERE id = :i AND "
            "property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "service request",
    )
    return r["property_id"], r["summary"], f"/team/requests/{rid}", "Service Request"


def _inspection(d, rid):
    r = _need(
        d.row(
            "SELECT i.property_id, i.space_id, i.kind::text AS kind, s.code FROM "
            "service.inspection i JOIN inventory.space s ON s.id = i.space_id WHERE i.id = :i "
            "AND i.property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "inspection",
    )
    title = f"{r['kind'].replace('_', ' ').title()} Inspection, {r['code']}"
    return r["property_id"], title, f"/team/sites/{r['space_id']}", "Inspection"


def _equipment(d, rid):
    r = _need(
        d.row(
            "SELECT property_id, coalesce(label, kind::text) AS name FROM inventory.equipment "
            "WHERE id = :i AND property_id = ANY(:p)",
            i=rid,
            p=d.team_properties,
        ),
        "equipment",
    )
    return r["property_id"], r["name"], f"/team/assets/equipment/{rid}", "Equipment"


def _legal(d, rid, aid):
    r = _need(
        d.row(
            "SELECT property_id, coalesce(case_number, 'Legal case') AS name FROM "
            "agreement.legal_matter WHERE id = :i AND agreement_id = :a AND property_id = "
            "ANY(:p)",
            i=rid,
            a=aid,
            p=d.team_properties,
        ),
        "legal case",
    )
    return r["property_id"], r["name"], f"/team/residents/{aid}/legal", "Legal Case"


def _person(d, rid, aid):
    r = _need(
        d.row(
            "SELECT a.property_id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name FROM agreement.agreement_party ap JOIN agreement.agreement "
            "a ON a.id = ap.agreement_id JOIN identity.party p ON p.id = ap.party_id WHERE "
            "ap.party_id = :i AND ap.agreement_id = :a AND a.property_id = ANY(:p) LIMIT 1",
            i=rid,
            a=aid,
            p=d.team_properties,
        ),
        "person on this household",
    )
    return r["property_id"], r["name"], f"/team/residents/{aid}", "Person"


def _account(d, number: int):
    r = _need(
        d.row(
            "SELECT a.account_code || ' ' || a.name AS name FROM ledger.account a JOIN "
            "ledger.entity_book b ON b.ledger_entity_id = a.entity_id WHERE a.id = :i AND "
            "b.entity_id = ANY(:p)",
            i=number,
            p=d.team_properties,
        ),
        "ledger account",
    )
    return _scoped(d), r["name"], f"/team/ledger/{number}", "Ledger Account"


def _entry(d, number: int):
    r = _need(
        d.row(
            "SELECT t.transaction_no AS name FROM ledger.transaction t JOIN ledger.entity_book "
            "b ON b.ledger_entity_id = t.entity_id WHERE t.id = :i AND b.entity_id = ANY(:p)",
            i=number,
            p=d.team_properties,
        ),
        "journal entry",
    )
    return _scoped(d), f"Entry {r['name']}", f"/team/ledger/entry/{number}", "Journal Entry"


def _render(request, d, record_type, record_id, loaded, *, problem=None, status=200):
    property_id, title, back, eyebrow = loaded
    found = fields.fields_for(d.session, property_id, record_type, record_id)
    resp = page(
        request,
        "team/more_details.html",
        d,
        **_base(d, None),
        title=title,
        back=back,
        eyebrow=eyebrow,
        action=str(request.url.path),
        sections=fields.sections(found),
        filled=sum(1 for f in found if f.value is not None or f.file_name),
        total=len(found),
        long_words=LONG_WORDS,
        record_type=record_type,
        can_admin=d.can("admin.fields", "V"),
        problem=problem,
    )
    resp.status_code = status
    return resp


async def _save(request, d, record_type, record_id, loaded):
    property_id = loaded[0]
    await form_of(request, d)  # where it came from, and its form token
    form: FormData = await request.form()  # the same form, kept whole: lists and files
    try:
        with attempt(d):
            changed = fields.save(d.session, property_id, record_type, record_id, form)
    except (fields.FieldRefused, Refused) as why:
        return _render(request, d, record_type, record_id, loaded, problem=str(why), status=422)
    return go(loaded[2], "more_details_saved" if changed else "details_unchanged")


def _pair(path: str, record_type: str, loader, *, kind=uuid.UUID):
    """A GET and POST for one record type's More Details page. A ledger account or entry
    has a number for its id; its custom fields hang on a stable id made from the number."""

    def rid_of(record_id):
        return record_id if kind is uuid.UUID else ledger_record(record_type, record_id)

    async def show(request: Request, record_id):
        with team_door(request) as d:
            return _render(request, d, record_type, rid_of(record_id), loader(d, record_id))

    async def save(request: Request, record_id):
        with team_door(request) as d:
            return await _save(request, d, record_type, rid_of(record_id), loader(d, record_id))

    # Set after definition, since this module's annotations are strings (PEP 563).
    for fn in (show, save):
        fn.__annotations__ = {"request": Request, "record_id": kind}
    router.add_api_route(path, show, methods=["GET"], name=f"more_{record_type}")
    router.add_api_route(path, save, methods=["POST"], name=f"more_{record_type}_save")


_pair("/properties/{record_id}/more", "property", _property)
_pair("/sites/{record_id}/more", "space", _space)
_pair("/unit-types/{record_id}/more", "space_category", _category)
_pair("/homes/{record_id}/more", "home", _home)
_pair("/residents/{record_id}/more", "agreement", _agreement)
_pair("/vendors/{record_id}/more", "vendor", _vendor)
_pair("/prospects/{record_id}/more", "prospect", _prospect)
_pair("/entities/{record_id}/more", "entity", _entity)
_pair("/requests/{record_id}/more", "service_issue", _issue)
_pair("/inspections/{record_id}/more", "inspection", _inspection)
_pair("/assets/equipment/{record_id}/more", "equipment", _equipment)
_pair("/ledger/accounts/{record_id}/more", "ledger_account", _account, kind=int)
_pair("/ledger/journal/entry/{record_id}/more", "ledger_entry", _entry, kind=int)


@router.get("/residents/{agreement_id}/people/{party_id}/more")
async def person_more(request: Request, agreement_id: uuid.UUID, party_id: uuid.UUID):
    with team_door(request) as d:
        return _render(request, d, "party", party_id, _person(d, party_id, agreement_id))


@router.post("/residents/{agreement_id}/people/{party_id}/more")
async def person_more_save(request: Request, agreement_id: uuid.UUID, party_id: uuid.UUID):
    with team_door(request) as d:
        return await _save(request, d, "party", party_id, _person(d, party_id, agreement_id))


@router.get("/residents/{agreement_id}/legal/{matter_id}/more")
async def legal_more(request: Request, agreement_id: uuid.UUID, matter_id: uuid.UUID):
    with team_door(request) as d:
        return _render(request, d, "legal_matter", matter_id, _legal(d, matter_id, agreement_id))


@router.post("/residents/{agreement_id}/legal/{matter_id}/more")
async def legal_more_save(request: Request, agreement_id: uuid.UUID, matter_id: uuid.UUID):
    with team_door(request) as d:
        return await _save(
            request, d, "legal_matter", matter_id, _legal(d, matter_id, agreement_id)
        )


# The register -------------------------------------------------------------------------------

KEY = re.compile(r"[^a-z0-9]+")


def _register(request, d, record_type: str, *, problem=None, f=None, status=200):
    if record_type not in fields.RECORD_WORDS:
        record_type = "property"
    pid = _scoped(d)
    found = fields.fields_for(d.session, pid, record_type, None)
    counts = {
        r["record_type"]: r["n"]
        for r in d.rows(
            "SELECT record_type, count(*) AS n FROM governance.field_definition WHERE "
            "entity_id = :p AND retired_at IS NULL AND NOT standard_key GROUP BY 1",
            p=pid,
        )
    }
    standard = {}
    for rt, *_ in fields.FIELDS:
        standard[rt] = standard.get(rt, 0) + 1
    resp = page(
        request,
        "team/fields_admin.html",
        d,
        **_base(d, "fields"),
        record_type=record_type,
        record_words=fields.RECORD_WORDS,
        data_types=list(fields.DATA_TYPES.items()),
        choice_sources=list(fields.CHOICE_SOURCES.items()),
        sections=fields.sections(found),
        section_names=sorted({x.section for x in found}),
        counts={k: standard.get(k, 0) + counts.get(k, 0) for k in fields.RECORD_WORDS},
        can_add=d.can("admin.fields", "A"),
        can_edit=d.can("admin.fields", "E"),
        can_retire=d.can("admin.fields", "D"),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/admin/fields")
def register(request: Request, record: str = "property"):
    with team_door(request) as d:
        return _register(request, d, record)


def _choices_of(form) -> list[str] | None:
    raw = form.get("choices") or ""
    picked = [x.strip()[:120] for x in raw.splitlines() if x.strip()]
    return list(dict.fromkeys(picked)) or None


def _section_of(form) -> str:
    new = (form.get("new_section") or "").strip()[:60]
    return new or (form.get("section") or "").strip()[:60] or "More Details"


@router.post("/admin/fields")
async def add_field(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        record_type = form.get("record_type", "")
        try:
            if record_type not in fields.RECORD_WORDS:
                raise Refused("Choose the record the field belongs to.")
            label = (form.get("label") or "").strip()[:120]
            if not label:
                raise Refused("Please give the field's name.")
            dtype = form.get("data_type", "")
            if dtype not in fields.DATA_TYPES:
                raise Refused("Choose what kind of field it is.")
            source = form.get("choice_source") or None
            if source and source not in fields.CHOICE_SOURCES:
                raise Refused("Choose where the list comes from.")
            choices = _choices_of(form)
            if dtype in ("choice", "choices") and not (choices or source):
                raise Refused("A list field needs its choices, one per line, or a list source.")
            key = KEY.sub("_", label.lower()).strip("_")[:70] or "field"
            if not key[0].isalpha():
                key = "f_" + key
            pid = _scoped(d)
            existing = {x.key for x in fields.fields_for(d.session, pid, record_type, None)}
            base, n = key, 2
            while key in existing:
                key, n = f"{base}_{n}", n + 1
            with attempt(d):
                d.session.execute(
                    text(
                        "INSERT INTO governance.field_definition (entity_id, record_type, key, "
                        "label, data_type, choices, section, position, required, choice_source) "
                        "VALUES (:e, :t, :k, :l, :dt, :c, :s, 500, :r, :cs)"
                    ),
                    {
                        "e": pid,
                        "t": record_type,
                        "k": key,
                        "l": label,
                        "dt": dtype,
                        "c": choices if dtype in ("choice", "choices") and not source else None,
                        "s": _section_of(form),
                        "r": form.get("required") == "yes",
                        "cs": source if dtype in ("choice", "choices") else None,
                    },
                )
        except Refused as why:
            return _register(request, d, record_type, problem=str(why), f=form, status=422)
        return go(f"/team/admin/fields?record={record_type}", "field_added")


def _field_or_404(d, record_type: str, key: str):
    pid = _scoped(d)
    for f in fields.fields_for(d.session, pid, record_type, None):
        if f.key == key:
            return pid, f
    raise HTTPException(404, "No such field.")


@router.post("/admin/fields/{record_type}/{key}/edit")
async def edit_field(request: Request, record_type: str, key: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        pid, f = _field_or_404(d, record_type, key)
        try:
            label = (form.get("label") or "").strip()[:120]
            if not label:
                raise Refused("Please give the field's name.")
            with attempt(d):
                defn = fields.ensure_definition(d.session, pid, record_type, f)
                choices = _choices_of(form)
                if f.data_type in ("choice", "choices") and not f.choice_source:
                    if not choices:
                        raise Refused("A list field needs at least one choice.")
                else:
                    choices = None
                d.session.execute(
                    text(
                        "UPDATE governance.field_definition SET label = :l, section = :s, "
                        "required = :r, choices = coalesce(:c, choices) WHERE id = :i"
                    ),
                    {
                        "l": label,
                        "s": _section_of(form),
                        "r": form.get("required") == "yes",
                        "c": choices,
                        "i": defn,
                    },
                )
        except Refused as why:
            return _register(request, d, record_type, problem=str(why), status=422)
        return go(f"/team/admin/fields?record={record_type}#f-{key}", "field_saved")


@router.post("/admin/fields/{record_type}/{key}/retire")
async def retire_field(request: Request, record_type: str, key: str):
    with team_door(request) as d:
        await form_of(request, d)
        pid, f = _field_or_404(d, record_type, key)
        with attempt(d):
            defn = fields.ensure_definition(d.session, pid, record_type, f)
            d.session.execute(
                text(
                    "UPDATE governance.field_definition SET retired_at = clock_timestamp() "
                    "WHERE id = :i"
                ),
                {"i": defn},
            )
        return go(f"/team/admin/fields?record={record_type}", "field_retired")
