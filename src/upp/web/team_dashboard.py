"""The live dashboard (decision 0040, PR 3): each person's dashboard assembled from the rights
their roles hold, by the one rule in upp.access.widgets. Nobody draws a dashboard per role.

A widget shows real figures when a provider below computes them from the record of truth,
under the caller's row-level security. A widget whose feature is live but has no provider
yet opens its screen. A widget whose feature is planned is a frame that names the register
functions it waits on, so the dashboard shows its whole shape and its gaps, never a number
that misleads. Every contact carries Call, Text and Email (Ara 2026-12-08, standing)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from upp.access.catalog import BY_KEY
from upp.access.widgets import BY_WIDGET, assemble
from upp.amenity import service as am
from upp.web.core import SCOPE_COOKIE, Door, page
from upp.web.team import STAGE_WORDS, _base, clock_state, residents, team_door
from upp.web.team_portfolio import portfolio

router = APIRouter(prefix="/team")

ZERO = Decimal(0)
SCOPE_WORDS = {
    "portfolio": "Portfolio",
    "district": "District",
    "property": "Property",
    "own": "My Work",
}


def dashboard_scope(d: Door, chosen: str | None) -> str:
    """The scope the dashboard is drawn at: the role's own scope until a property is chosen in
    the scope selector (or when Portfolio is chosen), the property scope once one is, and
    always `own` for a role scoped to its own work."""
    held = d.held.scope
    if held == "own":
        return "own"
    if chosen and chosen != "portfolio" and held != "property":
        return "property"
    return held


class Figures:
    """Computed once per request, shared by every widget that reads them."""

    def __init__(self, d: Door, scope: str):
        self.d = d
        self.scope = scope
        self._p = None
        self.ids = d.all_properties if scope in ("portfolio", "district") else d.team_properties

    @property
    def p(self) -> dict:
        if self._p is None:
            saved = self.d.all_properties
            self.d.all_properties = list(self.ids)
            try:
                self._p = portfolio(self.d)
            finally:
                self.d.all_properties = saved
        return self._p

    @property
    def t(self) -> dict:
        return self.p["totals"]

    def assets(self) -> list[dict]:
        return [a for g in self.p["groups"] for a in g["assets"]]


def _money(v) -> str:
    n = Decimal(v or 0)
    return f"{'-' if n < 0 else ''}${abs(n):,.0f}"


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1f}%"


# Figures for the strip: each returns (value, detail, link). ------------------------------


def k_occupancy(f: Figures):
    t = f.t
    return _pct(t["occupancy"]), f"{t['occupied']:,} of {t['units']:,} occupied", "/team/sites"


def k_vacant(f: Figures):
    t = f.t
    return f"{t['units'] - t['occupied']:,}", f"Of {t['units']:,} units", "/team/sites"


def k_noi(f: Figures):
    t = f.t
    if not t["expense"]:
        return "Not yet meaningful", "No expenses posted this year", "/team/ledger"
    return _money(t["income"] - t["expense"]), f"Year to date {t['year']}", "/team/ledger"


def k_open_balance(f: Figures):
    t = f.t
    return _money(t["owed"]), f"{t['owing']} households owing", "/team/balances"


def k_service_open(f: Figures):
    t = f.t
    late = f"{t['late']} past the clock" if t["late"] else "None past the clock"
    return str(t["open"]), late, "/team/requests"


def k_past_clock(f: Figures):
    return str(f.t["late"]), "Open requests past a clock", "/team/requests"


def k_on_time(f: Figures):
    r = f.t["on_time"]
    if not r.meaningful:
        return "Not yet meaningful", f"{r.whole} clocked; shown from {r.minimum}", None
    return _pct(r.pct), f"{r.part} of {r.whole} clocked, 30 days", "/team/requests"


def k_deposits(f: Figures):
    return _money(f.t["deposits"]), "In trust, per the ledger", "/team/ledger"


def k_cash(f: Figures):
    return _money(f.t["cash"]), "Bank accounts in the ledger", "/team/ledger"


def k_unsigned(f: Figures):
    t = f.t
    return str(t["unsigned"]), f"{t['signed']} signed", "/team/residents?show=waiting"


# Amenities (decision 0042): the bookings of every property in scope, in its own time. ------


def _amenity_props(f: Figures) -> list[tuple]:
    rows = f.d.rows(
        "SELECT pp.entity_id AS id, pp.time_zone FROM inventory.property_profile pp "
        "WHERE pp.entity_id = ANY(:p)",
        p=f.ids,
    )
    return [(r["id"], datetime.now(UTC).astimezone(ZoneInfo(r["time_zone"]))) for r in rows]


def k_amenity_today(f: Figures):
    conn = f.d.session.connection()
    today = next7 = due = 0
    for pid, now in _amenity_props(f):
        s = am.summary(conn, pid, now)
        today, next7, due = today + s["today"], next7 + s["next7"], due + s["deposits_due"]
    detail = f"{next7} more in the next 7 days"
    if due:
        detail += f" · {due} deposit{'s' if due != 1 else ''} to settle"
    return str(today), detail, "/team/amenities?show=today"


def c_amenities(f: Figures):
    conn = f.d.session.connection()
    rows: list[dict] = []
    due = 0
    for pid, now in _amenity_props(f):
        rows += am.bookings(conn, pid, now, show="upcoming", limit=6)
        due += am.summary(conn, pid, now)["deposits_due"]
    rows.sort(key=lambda b: b["during"].lower)
    return {"rows": rows[:6], "deposits_due": due}


# Maintenance (decisions 0043 to 0045): preventive work, parts, purchase orders. -------------


def k_pm_overdue(f: Figures):
    from upp.service import pm

    rows = pm.schedule(f.d.session, f.ids, _local_today(f))
    late = sum(1 for r in rows if r["state"] == "overdue")
    due = sum(1 for r in rows if r["state"] in ("due", "open"))
    return str(late), f"{due} open or due now", "/team/maintenance?show=overdue"


def k_parts_reorder(f: Figures):
    from upp.supply import stock

    rows = [r for r in stock.stock(f.d.session, f.ids) if r["suggest"] > 0]
    out = sum(1 for r in rows if r["state"] == "out")
    return str(len(rows)), f"{out} out of stock", "/team/maintenance/parts#reorder"


def k_po_waiting(f: Figures):
    from upp.supply import orders

    rows = orders.orders(f.d.session, f.ids, ("pending",))
    total = sum((r["total"] for r in rows), ZERO)
    return str(len(rows)), f"{_money(total)} waiting", "/team/maintenance/orders?show=pending"


def _local_today(f: Figures):
    from upp.web.team import _today, properties

    props = properties(f.d)
    return _today(props[0]["time_zone"]) if props else datetime.now(ZoneInfo("UTC")).date()


KPIS: dict[str, Callable[[Figures], tuple]] = {
    "k.pm_overdue": k_pm_overdue,
    "k.parts_reorder": k_parts_reorder,
    "k.po_waiting": k_po_waiting,
    "k.occupancy": k_occupancy,
    "k.vacant": k_vacant,
    "k.noi": k_noi,
    "k.open_balance": k_open_balance,
    "k.service_open": k_service_open,
    "k.past_clock": k_past_clock,
    "k.on_time": k_on_time,
    "k.deposits": k_deposits,
    "k.cash": k_cash,
    "k.unsigned": k_unsigned,
    "k.amenity_today": k_amenity_today,
}


# Cards: each returns a dict the template's macro of the same name renders. ---------------


def c_watch(f: Figures):
    return {"rows": f.p["watch"][:6], "more": max(len(f.p["watch"]) - 6, 0)}


def c_assets(f: Figures):
    return {"rows": f.assets()}


c_properties = c_assets


def c_noi(f: Figures):
    rows = f.assets()
    return {"rows": rows, "t": f.t}


def c_deposits(f: Figures):
    rows = f.assets()
    return {"rows": rows, "total": sum((a["deposits"] for a in rows), ZERO)}


def c_occupancy_class(f: Figures):
    rows = []
    for g in f.p["groups"]:
        u = sum(a["units"] for a in g["assets"])
        o = sum(a["occupied"] for a in g["assets"])
        rows.append({"code": g["code"], "words": g["words"], "units": u, "occupied": o})
    return {"rows": rows}


def c_service_queue(f: Figures, late_only: bool = False):
    now = datetime.now(ZoneInfo("UTC"))
    rows = [
        dict(r)
        for r in f.d.rows(
            "SELECT i.id, i.summary, i.status, i.response_due, i.resolution_due, "
            "i.category, c.response_late, c.resolution_late, "
            "(SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp "
            " ON sp.id = s.space_id WHERE s.agreement_id = i.agreement_id LIMIT 1) AS site "
            "FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id "
            "WHERE i.property_id = ANY(:p) AND i.status IN ('open', 'responded') "
            + ("AND (c.response_late OR c.resolution_late) " if late_only else "")
            + "ORDER BY (c.response_late OR c.resolution_late) DESC, "
            "coalesce(CASE WHEN i.status = 'open' THEN i.response_due END, i.resolution_due) "
            "NULLS LAST LIMIT 8",
            p=f.ids,
        )
    ]
    for r in rows:
        r["clock"] = clock_state(r, now)
    return {"rows": rows}


def c_past_clock(f: Figures):
    return c_service_queue(f, late_only=True)


def _contacts(d: Door, agreement_ids: list) -> dict:
    """The first lessee's phone and email per lease: Call takes voice else mobile, Text only
    mobile, Email only email (decision 0025)."""
    if not agreement_ids:
        return {}
    out: dict = {}
    for r in d.rows(
        "SELECT ap.agreement_id, cp.channel::text AS channel, cp.value "
        "FROM agreement.agreement_party ap JOIN identity.contact_point cp "
        "ON cp.party_id = ap.party_id AND cp.retired_at IS NULL "
        "WHERE ap.agreement_id = ANY(:a) AND ap.role = 'lessee' "
        "AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date) "
        "ORDER BY ap.agreement_id, ap.id, cp.channel",
        a=agreement_ids,
    ):
        by = out.setdefault(r["agreement_id"], {})
        by.setdefault(r["channel"], r["value"])
    return {
        a: {
            "call": by.get("voice") or by.get("sms"),
            "text": by.get("sms"),
            "email": by.get("email"),
        }
        for a, by in out.items()
    }


def c_aging(f: Figures):
    owing = residents(f.d, show="owing")
    top = owing[:6]
    reach = _contacts(f.d, [r["id"] for r in top])
    for r in top:
        r["reach"] = reach.get(r["id"], {})
    return {
        "rows": top,
        "count": len(owing),
        "total": sum((r["balance"] for r in owing), ZERO),
    }


def c_promises(f: Figures):
    rows = f.d.rows(
        "SELECT pp.agreement_id, pp.amount, pp.promised_on, a.reference, "
        "(SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp "
        " ON sp.id = s.space_id WHERE s.agreement_id = a.id LIMIT 1) AS site "
        "FROM agreement.promise_to_pay pp JOIN agreement.agreement a ON a.id = pp.agreement_id "
        "WHERE a.property_id = ANY(:p) AND pp.withdrawn_at IS NULL "
        "AND pp.promised_on >= current_date - 7 ORDER BY pp.promised_on LIMIT 8",
        p=f.ids,
    )
    return {"rows": [dict(r) for r in rows]}


def c_leases(f: Figures):
    rows = [r for r in residents(f.d, show="waiting")][:8]
    return {"rows": rows}


def c_broadcasts(f: Figures):
    rows = f.d.rows(
        "SELECT b.id, b.subject, b.channel::text AS channel, b.audience_label, b.created_at "
        "FROM comms.broadcast b WHERE b.property_id = ANY(:p) "
        "ORDER BY b.created_at DESC LIMIT 5",
        p=f.ids,
    )
    return {"rows": [dict(r) for r in rows]}


def c_roles(f: Figures):
    rows = f.d.rows(
        "SELECT r.key, r.name, r.scope, "
        "(SELECT count(*) FROM access.assignment x WHERE x.role_id = r.id "
        " AND x.valid @> now()) AS holders "
        "FROM access.role r WHERE r.retired_at IS NULL AND r.door = 'team' "
        "ORDER BY holders DESC, r.name LIMIT 8"
    )
    return {"rows": [dict(r) for r in rows]}


def c_legal(f: Figures):
    rows = [r for r in residents(f.d, show="all") if r["legal_stage"]]
    rows += [r for r in residents(f.d, show="past") if r["legal_stage"] and r not in rows]
    return {"rows": rows[:8]}


def c_benchmarks(f: Figures):
    """The largest gaps to benchmark in scope (decision 0048), one line per gap."""
    from upp.benchmark import service as bench
    from upp.web.team_portfolio import UNIT_TYPES

    owed = {a["id"]: a["owed"] for a in f.assets()}  # already read for the page
    data = bench.portfolio(f.d.session.connection(), f.ids, today=date.today(),
                           unit_types=UNIT_TYPES, owed=owed)  # fmt: skip
    return {"rows": data["gaps"][:5], "more": max(len(data["gaps"]) - 5, 0)}


def c_recovery(f: Figures):
    rows = f.d.rows(
        "SELECT rc.issue_id, rc.opened_at, i.summary FROM service.recovery_case rc "
        "JOIN service.service_issue i ON i.id = rc.issue_id "
        "WHERE i.property_id = ANY(:p) AND rc.satisfaction_confirmed_at IS NULL "
        "ORDER BY rc.opened_at LIMIT 6",
        p=f.ids,
    )
    return {"rows": [dict(r) for r in rows]}


def c_preventive(f: Figures):
    """Preventive work overdue, open or due, overdue first (decision 0042)."""
    from upp.service import pm
    from upp.web.team_assets import KIND_WORDS

    rows = [
        r
        for r in pm.schedule(f.d.session, f.ids, _local_today(f))
        if r["state"] in ("overdue", "open", "due")
    ]
    for r in rows:
        r["piece"] = pm.piece_name(r, KIND_WORDS)
    return {"rows": rows[:8], "count": len(rows)}


def c_equipment(f: Figures):
    """Community equipment whose planning life ends within two years, past life first."""
    from upp.service import pm
    from upp.web.team_assets import KIND_WORDS

    today = _local_today(f)
    fc = pm.forecast(f.d.session, f.ids, today)
    rows = [p for y in fc["years"][:3] for p in y["pieces"]]
    rows.sort(key=lambda r: r["life_ends"])
    for r in rows:
        r["kind_words"] = KIND_WORDS.get(r["kind"], r["kind"])
    return {"rows": rows[:8], "total": sum((r["replacement_cost"] or ZERO for r in rows), ZERO)}


def c_parts(f: Figures):
    """Stock lines at or below their reorder point, out of stock first (decision 0043)."""
    from upp.supply import stock

    order = {"out": 0, "short": 1, "reorder": 2}
    rows = [r for r in stock.stock(f.d.session, f.ids) if r["suggest"] > 0]
    rows.sort(key=lambda r: (order.get(r["state"], 3), r["name"]))
    return {"rows": rows[:8], "count": len(rows)}


def c_orders(f: Figures):
    """Open purchase orders, those waiting for approval first (decision 0044)."""
    from upp.supply import orders

    rows = orders.orders(f.d.session, f.ids, ("pending", "approved", "ordered", "received"))
    rank = {"pending": 0, "received": 1, "approved": 2, "ordered": 3}
    rows.sort(key=lambda r: rank[r["status"]])
    return {"rows": rows[:8]}


CARDS: dict[str, Callable[[Figures], dict]] = {
    "c.preventive": c_preventive,
    "c.equipment": c_equipment,
    "c.parts": c_parts,
    "c.orders": c_orders,
    "c.watch": c_watch,
    "c.assets": c_assets,
    "c.properties": c_properties,
    "c.occupancy_class": c_occupancy_class,
    "c.service_queue": c_service_queue,
    "c.past_clock": c_past_clock,
    "c.aging": c_aging,
    "c.promises": c_promises,
    "c.leases": c_leases,
    "c.broadcasts": c_broadcasts,
    "c.roles": c_roles,
    "c.recovery": c_recovery,
    "c.legal": c_legal,
    "c.deposits": c_deposits,
    "c.noi": c_noi,
    "c.amenities": c_amenities,
    "c.benchmarks": c_benchmarks,
}

ACTION_LINKS = {
    "New Request": "/team/requests#new",
    "Record Promise": "/team/balances",
    "New Broadcast": "/team/broadcasts#new",
    "Report Something": "/field",
    "New Role": "/team/admin/roles#new",
    "New Entry": "/team/ledger",
    "New Booking": "/team/amenities",
}


def _tile(w, f: Figures, provided: dict) -> dict:
    feature = BY_KEY[w.feature]
    tile = {
        "w": w,
        "feature": feature,
        "route": feature.route,
        "functions": ", ".join(feature.functions),
        "state": "frame" if feature.status == "planned" else "link",
        "data": None,
    }
    fn = provided.get(w.key)
    if fn is not None and f.ids:
        tile["data"] = fn(f)
        tile["state"] = "live"
    return tile


@router.get("/dashboard")
def dashboard(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "dashboard")
        scope = dashboard_scope(d, request.cookies.get(SCOPE_COOKIE))
        held = d.held
        dash = assemble(held.rights, scope, held.focus)
        f = Figures(d, scope)
        strip = [_tile(w, f, KPIS) for w in dash.strip]
        for t in strip:
            if t["state"] == "live":
                t["value"], t["detail"], t["href"] = t["data"]
        cards = [_tile(w, f, CARDS) for w in dash.cards]
        # An action shows only where its screen exists: a planned feature offers no button.
        actions = {
            k: (label, ACTION_LINKS[label])
            for k, label in dash.actions
            if label in ACTION_LINKS and BY_KEY[BY_WIDGET[k].action[0]].status != "planned"
        }
        as_of = datetime.now(ZoneInfo(ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"))
        return page(
            request,
            "team/dashboard.html",
            d,
            **ctx,
            dscope=scope,
            scope_words=SCOPE_WORDS,
            roles=held.roles,
            strip=strip,
            cards=cards,
            more=dash.more,
            actions=actions,
            stage_words=STAGE_WORDS,
            today_local=as_of.date(),
            as_of=as_of,
        )
