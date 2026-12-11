"""Filters and saved views on every register (Ara 2026-12-10, note 8; decision 0078).

Each module defines its standard criteria: preset views (Owing, Insurance lapsed, Overdue)
and the fields a person may filter on. A person adds their own conditions on top
(field, test, value), and can save the result as a named view, for themselves or shared
with the team. A view is only a query string, so it always shows the record as it stands.

Filtering runs over the rows the screen already reads under row-level security, so a view
can never show a row the caller could not otherwise see. Query string:

    ?preset=owing&f=balance:gt:0&f=trade:eq:plumbing&view=<saved view id>
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from sqlalchemy import text

from upp.web.core import FLASHES

FLASHES.update(
    {
        "view_saved": ("ok", "View saved. It is on the Views list for this register."),
        "view_retired": ("ok", "View removed from the list."),
        "view_name": ("guidance", "Give the view a name."),
        "view_exists": ("guidance", "You already have a view with that name here."),
    }
)

OPS = {
    "text": (("has", "contains"), ("eq", "is"), ("ne", "is not"), ("empty", "is empty"),
             ("set", "is not empty")),
    "choice": (("eq", "is"), ("ne", "is not"), ("empty", "is empty"), ("set", "is not empty")),
    "number": (("gt", "is more than"), ("lt", "is less than"), ("eq", "equals"),
               ("empty", "is empty"), ("set", "is not empty")),
    "date": (("before", "is before"), ("after", "is after"), ("eq", "is on"),
             ("empty", "is empty"), ("set", "is not empty")),
    "flag": (("yes", "is yes"), ("no", "is no")),
}  # fmt: skip
NO_VALUE = {"empty", "set", "yes", "no"}
MAX_CONDITIONS = 8


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"  # text, choice, number, date, flag
    options: tuple[tuple[str, str], ...] = ()
    get: Callable[[dict], Any] | None = None  # how to read it from a row; default row[key]

    def value(self, row: dict) -> Any:
        return self.get(row) if self.get else row.get(self.key)


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    conditions: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Spec:
    module: str
    path: str
    fields: tuple[Field, ...]
    presets: tuple[Preset, ...] = field(default_factory=tuple)

    def field(self, key: str) -> Field | None:
        return next((f for f in self.fields if f.key == key), None)


def _num(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v).replace(",", "").replace("$", "")) if v not in (None, "") else None
    except InvalidOperation:
        return None


def _day(v: Any) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def test(f: Field, op: str, want: str, row: dict) -> bool:
    got = f.value(row)
    if op == "empty":
        return got in (None, "", 0) if f.kind != "number" else got is None
    if op == "set":
        return got not in (None, "")
    if op == "yes":
        return bool(got)
    if op == "no":
        return not got
    if f.kind == "number":
        a, b = _num(got), _num(want)
        if a is None or b is None:
            return False
        return {"gt": a > b, "lt": a < b, "eq": a == b}.get(op, False)
    if f.kind == "date":
        a, b = _day(got), _day(want)
        if a is None or b is None:
            return False
        return {"before": a < b, "after": a > b, "eq": a == b}.get(op, False)
    a, b = str(got if got is not None else "").casefold(), want.casefold().strip()
    return {"has": b in a, "eq": a == b, "ne": a != b}.get(op, False)


def parse(spec: Spec, raw: list[str]) -> list[tuple[str, str, str]]:
    """Conditions from the query string; anything not on the module's list is dropped."""
    out = []
    for item in raw[:MAX_CONDITIONS]:
        key, _, rest = item.partition(":")
        op, _, value = rest.partition(":")
        f = spec.field(key)
        if f is None or op not in dict(OPS[f.kind]):
            continue
        if op not in NO_VALUE and not value.strip():
            continue
        if f.kind == "choice" and op in ("eq", "ne") and value not in dict(f.options):
            continue
        out.append((key, op, value[:120]))
    return out


def words(spec: Spec, cond: tuple[str, str, str]) -> str:
    key, op, value = cond
    f = spec.field(key)
    if f is None:
        return ""
    shown = dict(f.options).get(value, value) if f.kind == "choice" else value
    return f"{f.label} {dict(OPS[f.kind])[op]}" + ("" if op in NO_VALUE else f" {shown}")


def saved(session, module: str) -> list[dict]:
    return [
        dict(r)
        for r in session.execute(
            text(
                "SELECT id, name, query, shared, party_id = governance.actor_party() AS mine "
                "FROM ui.saved_view WHERE module = :m AND retired_at IS NULL "
                "ORDER BY shared, lower(name)"
            ),
            {"m": module},
        ).mappings()
    ]


def bar(request: Request, d, spec: Spec, rows: list[dict]) -> tuple[list[dict], dict]:
    """(rows as filtered, the context the filter bar draws from). A saved view's query
    stands in for the request's when ?view= names one the caller can see."""
    qp = request.query_params
    views = saved(d.session, spec.module)
    chosen = None
    if qp.get("view"):
        chosen = next((v for v in views if str(v["id"]) == qp.get("view")), None)
    if chosen is not None:
        from urllib.parse import parse_qs

        q = parse_qs(chosen["query"])
        preset_key, raw = (q.get("preset") or [""])[0], q.get("f", [])
    else:
        preset_key, raw = qp.get("preset", ""), qp.getlist("f")
        if qp.get("vf"):  # the Add Filter form, which sends its three parts apart
            raw = raw + [f"{qp.get('vf')}:{qp.get('vo', '')}:{qp.get('vv', '')}"]
    preset = next((p for p in spec.presets if p.key == preset_key), None)
    conds = parse(spec, raw)
    every = list(preset.conditions if preset else ()) + conds
    shown = [r for r in rows if all(test(spec.field(k), o, v, r) for k, o, v in every)]

    def link(**change) -> str:
        params: list[tuple[str, str]] = []
        p = change.get("preset", preset.key if preset else "")
        if p:
            params.append(("preset", p))
        for c in change.get("conds", conds):
            params.append(("f", ":".join(c)))
        return spec.path + ("?" + urlencode(params) if params else "")

    counts = {
        p.key: sum(1 for r in rows if all(test(spec.field(k), o, v, r) for k, o, v in p.conditions))
        for p in spec.presets
    }
    query = urlencode(
        ([("preset", preset.key)] if preset else []) + [("f", ":".join(c)) for c in conds]
    )
    ctx = {
        "spec": spec,
        "ops": OPS,
        "no_value": NO_VALUE,
        "preset": preset.key if preset else "",
        "presets": [
            {"key": p.key, "label": p.label, "count": counts[p.key], "href": link(preset=p.key)}
            for p in spec.presets
        ],
        "all_href": link(preset="", conds=conds),
        "conds": [
            {"words": words(spec, c), "drop": link(conds=[x for x in conds if x != c])}
            for c in conds
        ],
        "keep": ([("preset", preset.key)] if preset else []) + [("f", ":".join(c)) for c in conds],
        "reset": spec.path,
        "views": views,
        "view": chosen,
        "query": query if chosen is None else chosen["query"],
        "total": len(rows),
        "shown": len(shown),
        "filtered": bool(every),
    }
    return shown, ctx


# Saving and retiring a view -----------------------------------------------------------------

router = APIRouter(prefix="/team/views")


@router.post("")
async def save_view(request: Request):
    from upp.web.core import form_of, go
    from upp.web.team import team_door

    with team_door(request) as d:
        form = await form_of(request, d)
        spec = SPECS.get(form.get("module", ""))
        name = (form.get("name") or "").strip()[:60]
        if spec is None or not name:
            return go((spec.path if spec else "/team") + "#views", "view_name")
        exists = d.value(
            "SELECT 1 FROM ui.saved_view WHERE party_id = governance.actor_party() AND "
            "module = :m AND lower(name) = lower(:n) AND retired_at IS NULL",
            m=spec.module,
            n=name,
        )
        if exists:
            return go(spec.path + "#views", "view_exists")
        new = d.value(
            "INSERT INTO ui.saved_view (party_id, module, name, query, shared) VALUES "
            "(governance.actor_party(), :m, :n, :q, :s) RETURNING id",
            m=spec.module,
            n=name,
            q=(form.get("query") or "")[:2000],
            s=form.get("shared") == "yes",
        )
    return go(f"{spec.path}?view={new}", "view_saved")


@router.post("/{view_id}/retire")
async def retire_view(request: Request, view_id: uuid.UUID):
    from upp.web.core import form_of, go
    from upp.web.team import team_door

    with team_door(request) as d:
        await form_of(request, d)
        row = d.row(
            "UPDATE ui.saved_view SET retired_at = clock_timestamp() WHERE id = :v AND "
            "party_id = governance.actor_party() AND retired_at IS NULL RETURNING module",
            v=view_id,
        )
        spec = SPECS.get(row["module"]) if row else None
    return go(spec.path if spec else "/team", "view_retired")


SPECS: dict[str, Spec] = {}


def register(spec: Spec) -> Spec:
    SPECS[spec.module] = spec
    return spec


# The modules' standard criteria (Lodestone's pattern: the module sets the criteria, the
# person adds their own). Status words are the screens' own.

_RES_STATUS = (
    ("draft", "Lease not yet sent"),
    ("pending_signature", "Waiting for signature"),
    ("active", "Active"),
    ("notice_given", "Notice given"),
    ("ended", "Moved out"),
)
RESIDENTS = register(
    Spec(
        "residents",
        "/team/residents",
        (
            Field("names", "Household"),
            Field("site", "Home site"),
            Field("reference", "Lease"),
            Field("status", "Status", "choice", _RES_STATUS),
            Field("balance", "Balance", "number"),
            Field("open_requests", "Open requests", "number"),
            Field("legal_stage", "In eviction", "flag"),
        ),
        (
            Preset("owing", "Owing", (("balance", "gt", "0"),)),
            Preset("owing_500", "Owing Over $500", (("balance", "gt", "500"),)),
            Preset("credit", "In Credit", (("balance", "lt", "0"),)),
            Preset("requests", "Open Requests", (("open_requests", "gt", "0"),)),
            Preset("notice", "Notice Given", (("status", "eq", "notice_given"),)),
            Preset("legal", "In Eviction", (("legal_stage", "yes", ""),)),
        ),
    )
)

_INSURANCE = (("ok", "Current"), ("soon", "Ending soon"), ("lapsed", "Lapsed"),
              ("none", "None on file"))  # fmt: skip
VENDORS = register(
    Spec(
        "vendors",
        "/team/vendors",
        (
            Field("name", "Vendor"),
            Field("trade_words", "Trade"),
            Field("city", "City"),
            Field("region", "State"),
            Field("insurance", "Insurance", "choice", _INSURANCE),
            Field("insurance_until", "Insurance through", "date"),
            Field("w9_on_file", "W-9 on file", "flag"),
            Field("open_jobs", "Open work orders", "number"),
            Field("jobs", "Work orders, all time", "number"),
            Field("phone", "Phone"),
            Field("email", "Email"),
            Field("contact_name", "Contact name"),
        ),
        (
            Preset("open_work", "Open Work", (("open_jobs", "gt", "0"),)),
            Preset("lapsed", "Insurance Lapsed", (("insurance", "eq", "lapsed"),)),
            Preset("none", "No Insurance", (("insurance", "eq", "none"),)),
            Preset("no_w9", "W-9 Missing", (("w9_on_file", "no", ""),)),
            Preset("no_address", "No Address", (("address_line1", "empty", ""),)),
        ),
    )
)
# Address is filterable for the preset even though it is not offered as a column choice.
VENDORS = register(
    Spec(VENDORS.module, VENDORS.path,
         VENDORS.fields + (Field("address_line1", "Street address"),), VENDORS.presets)
)  # fmt: skip

SITES = register(
    Spec(
        "sites",
        "/team/sites",
        (
            Field("code", "Unit"),
            Field("kind", "Type"),
            Field("names", "Household"),
            Field("occupied", "Occupied", "flag", get=lambda r: bool(r.get("agreement_id"))),
            Field("monthly", "Monthly charges", "number"),
            Field("balance", "Balance", "number"),
            Field("home", "Has a home", "flag", get=lambda r: bool(r.get("home_id"))),
            Field("lower_at", "Moved in", "date"),
        ),
        (
            Preset("vacant", "Vacant", (("occupied", "no", ""),)),
            Preset("occupied", "Occupied", (("occupied", "yes", ""),)),
            Preset("owing", "Owing", (("balance", "gt", "0"),)),
            Preset("no_home", "Vacant Lot", (("occupied", "no", ""), ("home", "no", ""))),
        ),
    )
)

_STAGES = (("new", "New"), ("contacted", "Contacted"), ("touring", "Touring"),
           ("applied", "Applied"), ("leased", "Leased"), ("lost", "Lost"))  # fmt: skip
PROSPECTS = register(
    Spec(
        "prospects",
        "/team/prospects",
        (
            Field("name", "Name"),
            Field("stage", "Stage", "choice", _STAGES),
            Field("kind", "Wants"),
            Field("assigned", "Assigned to"),
            Field("budget", "Budget", "number"),
            Field("desired_on", "Move-in wanted", "date"),
            Field("last_contact", "Last contact", "date"),
            Field("created_at", "Added", "date"),
        ),
        (
            Preset("unassigned", "Unassigned", (("assigned", "empty", ""),)),
            Preset("no_contact", "Never Contacted", (("last_contact", "empty", ""),)),
            Preset("touring", "Touring", (("stage", "eq", "touring"),)),
            Preset("applied", "Applied", (("stage", "eq", "applied"),)),
        ),
    )
)

_REQ_STATUS = (("open", "Open"), ("responded", "Responded"), ("resolved", "Resolved"),
               ("closed", "Closed"), ("cancelled", "Cancelled"))  # fmt: skip
REQUESTS = register(
    Spec(
        "requests",
        "/team/requests",
        (
            Field("summary", "Request"),
            Field("category_name", "Category"),
            Field("status", "Status", "choice", _REQ_STATUS),
            Field("who", "Reported by"),
            Field("assigned", "Assigned to"),
            Field("site", "Home site"),
            Field("reported_at", "Reported", "date"),
            Field(
                "late",
                "Past the clock",
                "flag",
                get=lambda r: bool(r.get("response_late") or r.get("resolution_late")),
            ),
        ),
        (
            Preset("late", "Past The Clock", (("late", "yes", ""),)),
            Preset("unassigned", "Unassigned", (("assigned", "empty", ""),)),
            Preset("waiting", "Waiting On A Response", (("status", "eq", "open"),)),
        ),
    )
)
