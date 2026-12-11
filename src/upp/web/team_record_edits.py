"""Edit screens for records that had only an add form: vendors, equipment, parts and
preventive maintenance templates (decision 0076). Each edits the record's own columns from
lists wherever a list exists; what the record does not carry in a column is on its More
Details page. One template draws them all, so every edit screen reads the same way."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.supply.stock import CATEGORIES, UNITS
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, email_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_assets import KINDS
from upp.web.team_households import _prop
from upp.web.team_vendors import TRADES
from upp.web.vocab import COUNTRIES, REGIONS

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "record_saved": ("ok", "Saved."),
        "part_retired": ("ok", "Part retired. It stays on the record with its reason."),
        "template_retired": ("ok", "Template retired. Plans already made from it stay."),
        "retire_why": ("guidance", "Say why it is being retired, in a few words."),
    }
)


def _retire(action: str, feature: str, what: str) -> dict:
    """The Delete card on an edit screen (decision 0078): nothing is erased; the record is
    retired with its reason, behind the Delete right and a confirmation."""
    return {"action": action, "feature": feature, "what": what}


def _f(label, name, kind="text", *, options=(), blank=None, hint="", required=False,
       rule=None, attrs="", check_label="Yes"):  # fmt: skip
    return {
        "label": label, "name": name, "kind": kind, "options": options, "blank": blank,
        "hint": hint, "required": required, "rule": rule, "attrs": attrs,
        "check_label": check_label,
    }  # fmt: skip


def _page(request, d, *, status=200, **context):
    resp = page(request, "team/record_edit.html", d, **_base(d, context.pop("nav")), **context)
    resp.status_code = status
    return resp


# Vendors -----------------------------------------------------------------------------------

VENDOR_FIELDS = [
    _f("Business name", "name", required=True, rule="The Business"),
    _f("Trade", "trade", "select", options=TRADES),
    _f("Phone", "phone", "tel"),
    _f("Email", "email", "email"),
    _f("Fax", "fax", "tel"),
    _f("After-hours phone", "after_hours_phone", "tel", hint="Who answers for emergencies"),
    _f(
        "Street address",
        "address_line1",
        rule="Mailing Address",
        attrs='autocomplete="address-line1"',
    ),
    _f("Suite, unit or PO box", "address_line2", attrs='autocomplete="address-line2"'),
    _f("City", "city", attrs='autocomplete="address-level2"'),
    _f("State or province", "region", "select", options=REGIONS, blank="Choose"),
    _f("ZIP or postal code", "postal_code", attrs='autocomplete="postal-code"'),
    _f("Country", "country", "select", options=COUNTRIES),
    _f("Contact name", "contact_name", rule="Primary Contact"),
    _f("Title", "contact_title"),
    _f("Contact phone", "contact_phone", "tel"),
    _f("Contact email", "contact_email", "email"),
    _f("License number", "license_number", rule="Compliance"),
    _f("Insurance through", "insurance_until", "date"),
    _f("W-9", "w9_on_file", "check", check_label="On file"),
]


def _vendor(d, vendor_id):
    row = d.row(
        "SELECT v.id, p.organization_name AS name, v.party_id, v.trade::text AS trade, v.phone, "
        "v.email, v.license_number, v.insurance_until, v.w9_on_file, v.fax, v.after_hours_phone, "
        "v.address_line1, v.address_line2, v.city, v.region, v.postal_code, v.country, "
        "v.contact_name, v.contact_title, v.contact_phone, v.contact_email "
        "FROM service.vendor v JOIN "
        "identity.party p ON p.id = v.party_id WHERE v.id = :v AND (v.home_property_id = "
        "ANY(:p) OR EXISTS (SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = v.id "
        "AND vp.property_id = ANY(:p)))",
        v=vendor_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such vendor at your properties.")
    return dict(row)


def _vendor_page(request, d, v, *, f=None, problem=None, status=200):
    return _page(
        request, d, status=status, nav="vendors", title=f"Edit {v['name']}", eyebrow="Vendor",
        crumbs=[("/team/vendors", "Vendors"), (f"/team/vendors/{v['id']}", v["name"]),
                (None, "Edit")],
        fields=VENDOR_FIELDS, f=f or v, action=f"/team/vendors/{v['id']}/edit",
        submit="Save Vendor", cancel=f"/team/vendors/{v['id']}",
        more=f"/team/vendors/{v['id']}/more", problem=problem,
        retire=_retire(f"/team/vendors/{v['id']}/retire", "service.vendors", "Vendor"),
        lede="Bank details and payment terms are kept on Terms And Bank, behind their own right.",
    )  # fmt: skip


@router.get("/vendors/{vendor_id}/edit")
def edit_vendor_page(request: Request, vendor_id: uuid.UUID):
    with team_door(request) as d:
        return _vendor_page(request, d, _vendor(d, vendor_id))


@router.post("/vendors/{vendor_id}/edit")
async def edit_vendor(request: Request, vendor_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        v = _vendor(d, vendor_id)
        try:
            name = need(form, "name", "business name", 160)
            trade = form.get("trade") or ""
            if trade not in dict(TRADES):
                raise Refused("Choose the trade from the list.")
            region = form.get("region") or None
            if region and region not in dict(REGIONS):
                raise Refused("Choose the state or province from the list.")
            country = form.get("country") or "US"
            if country not in dict(COUNTRIES):
                raise Refused("Choose the country from the list.")
            with attempt(d):
                d.session.execute(
                    text("UPDATE identity.party SET organization_name = :n WHERE id = :p"),
                    {"n": name, "p": v["party_id"]},
                )
                d.session.execute(
                    text(
                        "UPDATE service.vendor SET trade = CAST(:t AS service.vendor_trade), "
                        "phone = :ph, email = :em, license_number = :lic, insurance_until = :ins, "
                        "w9_on_file = :w9, fax = :fax, after_hours_phone = :ah, "
                        "address_line1 = :a1, address_line2 = :a2, city = :city, "
                        "region = :reg, postal_code = :zip, country = :ctry, "
                        "contact_name = :cn, contact_title = :ct, contact_phone = :cp, "
                        "contact_email = :ce WHERE id = :v"
                    ),
                    {
                        "t": trade,
                        "ph": text_of(form, "phone", 30),
                        "em": email_of(form, "email"),
                        "lic": text_of(form, "license_number", 60),
                        "ins": day_of(form, "insurance_until", "insurance date"),
                        "w9": form.get("w9_on_file") == "yes",
                        "fax": text_of(form, "fax", 30),
                        "ah": text_of(form, "after_hours_phone", 30),
                        "a1": text_of(form, "address_line1", 120),
                        "a2": text_of(form, "address_line2", 120),
                        "city": text_of(form, "city", 80),
                        "reg": region,
                        "zip": text_of(form, "postal_code", 12),
                        "ctry": country,
                        "cn": text_of(form, "contact_name", 120),
                        "ct": text_of(form, "contact_title", 80),
                        "cp": text_of(form, "contact_phone", 30),
                        "ce": email_of(form, "contact_email"),
                        "v": v["id"],
                    },
                )
        except Refused as why:
            return _vendor_page(request, d, v, f=form, problem=str(why), status=422)
        return go(f"/team/vendors/{vendor_id}", "record_saved")


# Equipment ---------------------------------------------------------------------------------


def _equipment(d, equipment_id):
    row = d.row(
        "SELECT q.id, q.kind::text AS kind, q.owned_by, q.make, q.model, q.serial_number, "
        "q.installed_on, q.warranty_until, q.label, q.place, s.code AS site FROM "
        "inventory.equipment q LEFT JOIN inventory.space s ON s.id = q.space_id WHERE q.id = :q "
        "AND q.property_id = ANY(:p) AND q.retired_at IS NULL",
        q=equipment_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such equipment at your community.")
    return dict(row)


def _equipment_fields(d):
    sites = [
        (r["code"], r["code"])
        for r in d.rows(
            "SELECT code FROM inventory.space WHERE property_id = ANY(:p) AND retired_at IS NULL "
            "AND inventory.is_rentable(space_type) ORDER BY code",
            p=d.team_properties,
        )
    ]
    return [
        _f("Kind", "kind", "select", options=KINDS, rule="What It Is"),
        _f("Make", "make"),
        _f("Model", "model"),
        _f("Serial number", "serial_number"),
        _f("Tag", "label", hint="The asset tag or a short name"),
        _f(
            "Owned by",
            "owned_by",
            "select",
            options=[("community", "The community"), ("resident", "The resident")],
            rule="Where It Is",
        ),  # fmt: skip
        _f("Unit", "site", "select", options=sites, blank="Not in a unit"),
        _f("Or a common place", "place", hint="Such as Clubhouse or Lift Station 2"),
        _f("Installed", "installed_on", "date", rule="Dates"),
        _f("Warranty through", "warranty_until", "date"),
    ]


def _equipment_page(request, d, q, *, f=None, problem=None, status=200):
    words = dict(KINDS).get(q["kind"], "Equipment")
    return _page(
        request, d, status=status, nav="assets", title=f"Edit {words}", eyebrow="Equipment",
        crumbs=[("/team/assets", "Assets"), (f"/team/assets/equipment/{q['id']}", words),
                (None, "Edit")],
        fields=_equipment_fields(d), f=f or q, action=f"/team/assets/equipment/{q['id']}/edit",
        submit="Save Equipment", cancel=f"/team/assets/equipment/{q['id']}",
        more=f"/team/assets/equipment/{q['id']}/more", problem=problem, lede=None,
        retire=_retire(f"/team/assets/equipment/{q['id']}/retire", "units.equipment", "Equipment"),
    )  # fmt: skip


@router.get("/assets/equipment/{equipment_id}/edit")
def edit_equipment_page(request: Request, equipment_id: uuid.UUID):
    with team_door(request) as d:
        return _equipment_page(request, d, _equipment(d, equipment_id))


@router.post("/assets/equipment/{equipment_id}/edit")
async def edit_equipment(request: Request, equipment_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        q = _equipment(d, equipment_id)
        try:
            kind = form.get("kind") or ""
            if kind not in dict(KINDS):
                raise Refused("Choose the kind from the list.")
            owned = form.get("owned_by") or ""
            if owned not in ("community", "resident"):
                raise Refused("Choose who owns it.")
            site = form.get("site") or ""
            place = text_of(form, "place", 120)
            space = None
            if site:
                space = d.value(
                    "SELECT id FROM inventory.space WHERE property_id = ANY(:p) AND code = :c "
                    "AND retired_at IS NULL",
                    p=d.team_properties,
                    c=site,
                )
                if space is None:
                    raise Refused("Choose the unit from the list.")
            if bool(space) == bool(place):
                raise Refused("Give the unit it is in, or the common place, but not both.")
            installed = day_of(form, "installed_on", "installed date")
            warranty = day_of(form, "warranty_until", "warranty date")
            if installed and warranty and warranty < installed:
                raise Refused("The warranty ends before it was installed.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE inventory.equipment SET kind = CAST(:k AS "
                        "inventory.equipment_kind), owned_by = :o, make = :mk, model = :md, "
                        "serial_number = :sn, label = :l, space_id = :s, place = :pl, "
                        "installed_on = :i, warranty_until = :w WHERE id = :q"
                    ),
                    {
                        "k": kind,
                        "o": owned,
                        "mk": text_of(form, "make", 80),
                        "md": text_of(form, "model", 80),
                        "sn": text_of(form, "serial_number", 80),
                        "l": text_of(form, "label", 80),
                        "s": space,
                        "pl": place,
                        "i": installed,
                        "w": warranty,
                        "q": q["id"],
                    },  # fmt: skip
                )
        except Refused as why:
            return _equipment_page(request, d, q, f=form, problem=str(why), status=422)
        return go(f"/team/assets/equipment/{equipment_id}", "record_saved")


# Parts -------------------------------------------------------------------------------------


def _part(d, part_id):
    row = d.row(
        "SELECT id, sku, name, unit, category, make, part_number, preferred_vendor_id, "
        "fits_kind FROM supply.part WHERE id = :i AND property_id = ANY(:p) "
        "AND retired_at IS NULL",
        i=part_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such part here.")
    return dict(row)


def _part_fields(d):
    vendors = [
        (r["id"], r["name"])
        for r in d.rows(
            "SELECT v.id, p.organization_name AS name FROM service.vendor v JOIN identity.party "
            "p ON p.id = v.party_id WHERE v.retired_at IS NULL AND v.home_property_id = ANY(:p) "
            "ORDER BY 2",
            p=d.team_properties,
        )
    ]
    return [
        _f("SKU", "sku", required=True, rule="The Part"),
        _f("Name", "name", required=True),
        _f("Category", "category", "select", options=CATEGORIES),
        _f("Counted by the", "unit", "select", options=[(u, u) for u in UNITS]),
        _f("Make", "make", rule="Buying It"),
        _f("Part number", "part_number"),
        _f(
            "Preferred vendor", "preferred_vendor_id", "select", options=vendors, blank="None"
        ),  # fmt: skip
        _f("Fits", "fits_kind", "select", options=KINDS, blank="Any equipment"),
    ]


def _part_page(request, d, x, *, f=None, problem=None, status=200):
    return _page(
        request, d, status=status, nav="maintenance", title=f"Edit {x['name']}", eyebrow="Part",
        crumbs=[("/team/maintenance/parts", "Parts"), (None, x["name"]), (None, "Edit")],
        fields=_part_fields(d), f=f or x, action=f"/team/maintenance/parts/{x['id']}/edit",
        submit="Save Part", cancel="/team/maintenance/parts", more=None, problem=problem,
        retire=_retire(f"/team/maintenance/parts/{x['id']}/retire", "service.parts", "Part"),
        lede="Stock levels, bins and counts are kept on the Parts page.",
    )  # fmt: skip


@router.get("/maintenance/parts/{part_id}/edit")
def edit_part_page(request: Request, part_id: uuid.UUID):
    with team_door(request) as d:
        return _part_page(request, d, _part(d, part_id))


@router.post("/maintenance/parts/{part_id}/edit")
async def edit_part(request: Request, part_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _part(d, part_id)
        try:
            sku = need(form, "sku", "SKU", 40)
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,39}$", sku):
                raise Refused("A SKU is letters, digits, dots, dashes and slashes.")
            category = form.get("category") or ""
            if category not in dict(CATEGORIES):
                raise Refused("Choose the category from the list.")
            unit = form.get("unit") or ""
            if unit not in UNITS:
                raise Refused("Choose how it is counted.")
            vendor = form.get("preferred_vendor_id") or None
            fits = form.get("fits_kind") or None
            if fits and fits not in dict(KINDS):
                raise Refused("Choose what it fits from the list.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE supply.part SET sku = :s, name = :n, category = :c, unit = :u, "
                        "make = :mk, part_number = :pn, preferred_vendor_id = :v, "
                        "fits_kind = :fk WHERE id = :i"
                    ),
                    {
                        "s": sku,
                        "n": need(form, "name", "name", 120),
                        "c": category,
                        "u": unit,
                        "mk": text_of(form, "make", 80),
                        "pn": text_of(form, "part_number", 80),
                        "v": vendor,
                        "fk": fits,
                        "i": x["id"],
                    },  # fmt: skip
                )
        except Refused as why:
            return _part_page(request, d, x, f=form, problem=str(why), status=422)
        return go("/team/maintenance/parts", "record_saved")


# Preventive maintenance templates ----------------------------------------------------------


def _template(d, template_id):
    row = d.row(
        "SELECT id, name, kind, make, trigger, every, every_meter, season, lead_days, "
        "est_minutes, source FROM service.pm_template WHERE id = :i AND retired_at IS NULL "
        "AND property_id = ANY(:p)",
        i=template_id,
        p=d.team_properties,
    )
    if row is None:
        # The shared library's templates are the manufacturers' and codes' own; a property
        # edits only the templates it wrote.
        raise HTTPException(404, "No such template of this property's own.")
    x = dict(row)
    x["every_days"] = x["every"].days if x["every"] else None
    return x


TEMPLATE_FIELDS = [
    _f("Name", "name", required=True, rule="The Template"),
    _f("Manufacturer", "make", hint="Leave blank when it fits every make"),
    _f(
        "Every (days)",
        "every_days",
        attrs='inputmode="numeric"',
        rule="Schedule",
        hint="For a time-based template",
    ),  # fmt: skip
    _f(
        "Every (meter)",
        "every_meter",
        attrs='inputmode="decimal"',
        hint="For a meter-based template, such as 250 hours",
    ),  # fmt: skip
    _f(
        "Season",
        "season",
        "select",
        options=[
            ("spring", "Spring"),
            ("summer", "Summer"),
            ("fall", "Fall"),
            ("winter", "Winter"),
        ],
        blank="Not seasonal",
    ),  # fmt: skip
    _f("Lead days", "lead_days", "select", options=[(str(n), str(n)) for n in range(0, 61)]),
    _f("Minutes it takes", "est_minutes", attrs='inputmode="numeric"'),
    _f("Source", "source", hint="The manual, code or standard it follows"),
]


def _template_page(request, d, x, *, f=None, problem=None, status=200):
    return _page(
        request, d, status=status, nav="maintenance", title=f"Edit {x['name']}",
        eyebrow="Maintenance Template",
        crumbs=[("/team/maintenance/templates", "Templates"), (None, x["name"]),
                (None, "Edit")],
        fields=TEMPLATE_FIELDS, f=f or x, action=f"/team/maintenance/templates/{x['id']}/edit",
        submit="Save Template", cancel="/team/maintenance/templates", more=None,
        problem=problem,
        retire=_retire(
            f"/team/maintenance/templates/{x['id']}/retire", "service.preventive", "Template"
        ),
        lede=f"Its trigger ({x['trigger']}) is fixed; plans already scheduled from it keep "
        "their next date.",
    )  # fmt: skip


@router.get("/maintenance/templates/{template_id}/edit")
def edit_template_page(request: Request, template_id: uuid.UUID):
    with team_door(request) as d:
        _prop(d)
        return _template_page(request, d, _template(d, template_id))


@router.post("/maintenance/templates/{template_id}/edit")
async def edit_template(request: Request, template_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _template(d, template_id)
        try:
            days = text_of(form, "every_days", 6)
            meter = text_of(form, "every_meter", 12)
            season = form.get("season") or None
            if x["trigger"] == "time" and not (days and days.isdigit() and int(days) > 0):
                raise Refused("A time-based template repeats every so many days.")
            if x["trigger"] == "meter" and not meter:
                raise Refused("A meter-based template repeats every so many meter units.")
            if x["trigger"] == "season" and season not in ("spring", "summer", "fall", "winter"):
                raise Refused("Choose the season.")
            minutes = text_of(form, "est_minutes", 5)
            if minutes and not minutes.isdigit():
                raise Refused("Give the minutes as a whole number.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE service.pm_template SET name = :n, make = :mk, every = :e, "
                        "every_meter = :m, season = :s, lead_days = :ld, est_minutes = :em, "
                        "source = :src WHERE id = :i"
                    ),
                    {
                        "n": need(form, "name", "name", 120),
                        "mk": text_of(form, "make", 80),
                        "e": timedelta(days=int(days)) if x["trigger"] == "time" else None,
                        "m": meter if x["trigger"] == "meter" else None,
                        "s": season if x["trigger"] == "season" else None,
                        "ld": int(form.get("lead_days") or 7),
                        "em": int(minutes) if minutes else None,
                        "src": need(form, "source", "source", 300),
                        "i": x["id"],
                    },  # fmt: skip
                )
        except Refused as why:
            return _template_page(request, d, x, f=form, problem=str(why), status=422)
        return go("/team/maintenance/templates", "record_saved")


# Retiring a part or a template (decision 0078) ---------------------------------------------


@router.post("/maintenance/parts/{part_id}/retire")
async def retire_part(request: Request, part_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _part(d, part_id)
        why = (form.get("why") or "").strip()
        if len(why) < 3:
            return go(f"/team/maintenance/parts/{part_id}/edit", "retire_why")
        d.value(
            "UPDATE supply.part SET retired_at = clock_timestamp(), retired_why = :w "
            "WHERE id = :i RETURNING id",
            w=why,
            i=x["id"],
        )
    return go("/team/maintenance/parts", "part_retired")


@router.post("/maintenance/templates/{template_id}/retire")
async def retire_template(request: Request, template_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _template(d, template_id)
        why = (form.get("why") or "").strip()
        if len(why) < 3:
            return go(f"/team/maintenance/templates/{template_id}/edit", "retire_why")
        d.value(
            "UPDATE service.pm_template SET retired_at = clock_timestamp(), retired_why = :w "
            "WHERE id = :i RETURNING id",
            w=why,
            i=x["id"],
        )
    return go("/team/maintenance/templates", "template_retired")
