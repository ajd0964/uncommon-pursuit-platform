"""The portfolio level of the console (decision 0016): every asset the caller can see, side
by side, with the figures an asset manager reads first, and the scope selector and search
that make the hierarchy (portfolio, asset, record) visible on every screen.

Every figure is computed from the record of truth under the caller's row-level security:
occupancy from the occupancy claims, charges from the charge schedules, balances, deposits
and cash from the journal, service from the clocks fixed at reporting. A figure that cannot
be computed honestly yet (a trend with fewer than three month ends, an on-time rate on fewer
than ten clocked requests, a comparison with no budget) is shown as not yet meaningful, with
the reason, never as a number that misleads."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from upp.config import is_production
from upp.market import service as market
from upp.web import compare, rail
from upp.web.core import SCOPE_COOKIE, Door, page
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team")

ZERO = Decimal(0)
# What counts as a unit, in each asset class's own words: a home site, an apartment, a
# suite, a room, a rental home. A home placed on a lot is an asset on the unit, not a unit.
UNIT_TYPES = [
    "lot",
    "apartment",
    "home",
    "retail_suite",
    "office_suite",
    "rv_site",
    "hotel_room",
    "cottage",
]
# Below these, a rate or a trend is "not yet meaningful" (design system rule 7).
MIN_CLOCKED = 10
MIN_MONTH_ENDS = 3

CLASS_ORDER = ["manufactured_housing", "multifamily", "mixed_use", "hospitality"]
CLASS_WORDS = {
    "manufactured_housing": "Manufactured housing",
    "multifamily": "Multifamily",
    "mixed_use": "Mixed use",
    "hospitality": "Hospitality",
}
UNIT_WORDS = {
    "manufactured_housing": "sites",
    "multifamily": "apts",
    "mixed_use": "units",
    "hospitality": "rooms",
}


# Each figure is one grouped pass for every property in view, joined back by property,
# never a subquery run property by property (decision 0070).
ASSETS_SQL = """
WITH sp AS (
  SELECT s.property_id, count(*) AS units,
         count(*) FILTER (WHERE EXISTS (SELECT 1 FROM inventory.occupancy_claim oc
             WHERE oc.space_id = s.id AND oc.released_at IS NULL AND oc.during @> now()))
             AS occupied
    FROM inventory.space s
   WHERE s.property_id = ANY(:p) AND s.space_type::text = ANY(:units) AND s.retired_at IS NULL
   GROUP BY s.property_id
), ch AS (
  SELECT a.property_id, sum(cs.amount) AS monthly_charges
    FROM agreement.charge_schedule cs JOIN agreement.agreement a ON a.id = cs.agreement_id
   WHERE a.property_id = ANY(:p) AND a.status NOT IN ('ended', 'cancelled')
     AND cs.frequency = 'monthly' AND cs.code NOT LIKE 'amenity\\_%'
     AND cs.effective @> current_date
   GROUP BY a.property_id
), ag AS (
  SELECT a.property_id,
         count(*) FILTER (WHERE a.status IN ('draft', 'pending_signature')) AS unsigned,
         count(*) FILTER (WHERE a.status = 'active') AS signed
    FROM agreement.agreement a WHERE a.property_id = ANY(:p)
   GROUP BY a.property_id
)
SELECT e.id, e.shortcode, coalesce(e.display_name, e.legal_name) AS name,
       pp.primary_asset_class AS asset_class, pp.locality, pp.region, pp.time_zone,
       coalesce(sp.units, 0) AS units, coalesce(sp.occupied, 0) AS occupied,
       coalesce(ch.monthly_charges, 0) AS monthly_charges,
       coalesce(ag.unsigned, 0) AS unsigned, coalesce(ag.signed, 0) AS signed
  FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id
  LEFT JOIN sp ON sp.property_id = e.id
  LEFT JOIN ch ON ch.property_id = e.id
  LEFT JOIN ag ON ag.property_id = e.id
 WHERE e.id = ANY(:p)
"""

# Balances come from the account-by-day totals the database keeps on every posting
# (ledger.account_day, decision 0070), not from summing every journal line in view.
BOOKS_SQL = """
SELECT b.entity_id AS id,
       coalesce(sum(m.amount) FILTER (WHERE acc.account_type = 'RECEIVABLE'), 0)
           AS receivable,
       coalesce(sum(m.amount) FILTER (WHERE acc.account_type = 'BANK'), 0) AS cash,
       -coalesce(sum(m.amount) FILTER (WHERE lower(acc.name) = 'security deposits held'),
           0) AS deposits,
       -coalesce(sum(m.amount) FILTER (WHERE acc.account_type::text IN
           ('OPERATING_REVENUE') AND m.day >= :y), 0)
           AS income,
       coalesce(sum(m.amount) FILTER (WHERE acc.account_type::text IN
           ('OPERATING_EXPENSE', 'DIRECT_EXPENSE', 'OVERHEAD_EXPENSE')
           AND lower(acc.name) NOT IN ('depreciation expense', 'impairment loss')
           AND m.day >= :y), 0) AS expense
  FROM ledger.account_day m
  JOIN ledger.entity_book b ON b.ledger_entity_id = m.ledger_entity_id
  JOIN ledger.account acc ON acc.id = m.account_id
 WHERE b.entity_id = ANY(:p)
 GROUP BY b.entity_id
"""

# What households owe, from each lease's receivable balance the database keeps as postings
# land (ledger.agreement_receivable, decision 0070).
OWING_SQL = """
SELECT property_id AS id, count(*) AS households, sum(balance) AS owed
  FROM ledger.agreement_receivable
 WHERE property_id = ANY(:p) AND balance > 0
 GROUP BY property_id
"""

SERVICE_SQL = """
SELECT i.property_id AS id,
       count(*) FILTER (WHERE i.status IN ('open', 'responded')) AS open,
       count(*) FILTER (WHERE i.status IN ('open', 'responded')
           AND (c.response_late OR c.resolution_late)) AS late,
       count(*) FILTER (WHERE i.reported_at >= now() - interval '30 days'
           AND i.response_due IS NOT NULL AND (i.responded_at IS NOT NULL OR c.response_late))
           AS clocked,
       count(*) FILTER (WHERE i.reported_at >= now() - interval '30 days'
           AND i.response_due IS NOT NULL AND i.responded_at IS NOT NULL
           AND NOT c.response_late) AS met
  FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id
 WHERE i.property_id = ANY(:p)
 GROUP BY i.property_id
"""

# Month-end receivable balances, one row per month from the first posting: the trend behind
# the open balance figure.
TREND_SQL = """
WITH books AS (
  SELECT date_trunc('month', m.day)::date AS month, m.amount, acc.account_type
    FROM ledger.account_day m
    JOIN ledger.entity_book b ON b.ledger_entity_id = m.ledger_entity_id
    JOIN ledger.account acc ON acc.id = m.account_id
   WHERE b.entity_id = ANY(:p)
), months AS (
  SELECT generate_series(min(month), date_trunc('month', current_date), interval '1 month')::date
         AS m
    FROM books
)
SELECT months.m,
       sum(coalesce(r.amount, 0)) OVER (ORDER BY months.m) AS receivable
  FROM months
  LEFT JOIN (SELECT month, sum(amount) AS amount FROM books
              WHERE account_type = 'RECEIVABLE' GROUP BY month) r ON r.month = months.m
 ORDER BY months.m
"""


@dataclass
class Rate:
    """A share that is shown only once its base is large enough to mean something."""

    part: int
    whole: int
    minimum: int

    @property
    def meaningful(self) -> bool:
        return self.whole >= self.minimum

    @property
    def pct(self) -> Decimal | None:
        if not self.whole:
            return None
        return Decimal(self.part) / Decimal(self.whole) * 100


def _pct(part, whole) -> Decimal | None:
    return (Decimal(part) / Decimal(whole) * 100) if whole else None


def portfolio(d: Door) -> dict:
    ids = d.all_properties
    year = date.today().year
    assets = [dict(r) for r in d.rows(ASSETS_SQL, p=ids, units=UNIT_TYPES)]
    books = {r["id"]: r for r in d.rows(BOOKS_SQL, p=ids, y=date(year, 1, 1))}
    owing = {r["id"]: r for r in d.rows(OWING_SQL, p=ids)}
    service = {r["id"]: r for r in d.rows(SERVICE_SQL, p=ids)}
    for a in assets:
        b = books.get(a["id"]) or {}
        sv = service.get(a["id"]) or {}
        a["receivable"] = b.get("receivable", ZERO)
        a["cash"] = b.get("cash", ZERO)
        a["deposits"] = b.get("deposits", ZERO)
        a["income"] = b.get("income", ZERO)
        a["expense"] = b.get("expense", ZERO)
        # Open balance is what households owe, the figure the open balance screen opens to;
        # receivables is the ledger's net, credits included. Both are shown, never confused.
        a["owing"] = (owing.get(a["id"]) or {}).get("households", 0)
        a["owed"] = (owing.get(a["id"]) or {}).get("owed") or ZERO
        a["open"] = sv.get("open", 0)
        a["late"] = sv.get("late", 0)
        a["on_time"] = Rate(sv.get("met", 0), sv.get("clocked", 0), MIN_CLOCKED)
        a["occupancy"] = _pct(a["occupied"], a["units"])
        a["owed_share"] = _pct(a["owed"], a["monthly_charges"])
        a["class_words"] = CLASS_WORDS.get(a["asset_class"], a["asset_class"])
        a["unit_words"] = UNIT_WORDS.get(a["asset_class"], "units")
        a["avg_charge"] = (a["monthly_charges"] / a["occupied"]) if a["occupied"] else None
    groups = []
    for cls in CLASS_ORDER:
        members = sorted((a for a in assets if a["asset_class"] == cls), key=lambda a: a["name"])
        if members:
            groups.append({"code": cls, "words": CLASS_WORDS[cls], "assets": members})

    def total(key):
        return sum((a[key] for a in assets), ZERO)

    units = sum(a["units"] for a in assets)
    occupied = sum(a["occupied"] for a in assets)
    met = sum(a["on_time"].part for a in assets)
    clocked = sum(a["on_time"].whole for a in assets)
    trend = [dict(r) for r in d.rows(TREND_SQL, p=ids)] if ids else []
    totals = {
        "assets": len(assets),
        "units": units,
        "occupied": occupied,
        "occupancy": _pct(occupied, units),
        "monthly_charges": total("monthly_charges"),
        "receivable": total("receivable"),
        "owed": total("owed"),
        "cash": total("cash"),
        "deposits": total("deposits"),
        "income": total("income"),
        "expense": total("expense"),
        "owing": sum(a["owing"] for a in assets),
        "open": sum(a["open"] for a in assets),
        "late": sum(a["late"] for a in assets),
        "unsigned": sum(a["unsigned"] for a in assets),
        "signed": sum(a["signed"] for a in assets),
        "on_time": Rate(met, clocked, MIN_CLOCKED),
        "classes": len(groups),
        "year": year,
    }
    totals["owed_share"] = _pct(totals["owed"], totals["monthly_charges"])
    return {
        "groups": groups,
        "totals": totals,
        "trend": trend,
        "trend_ready": len(trend) >= MIN_MONTH_ENDS,
        "watch": watch_list(assets),
        "as_of": datetime.now(ZoneInfo(assets[0]["time_zone"])) if assets else None,
    }


def watch_list(assets: list[dict]) -> list[dict]:
    """What needs an asset manager's eye, in order of weight. Each line names its rule, so a
    reader can see why it is there; nothing is inferred beyond the figures shown."""
    out = []
    for a in assets:
        if a["late"]:
            out.append(
                {
                    "tag": "Risk",
                    "kind": "risk",
                    "asset": a,
                    "what": f"{a['late']} service "
                    f"{'request is' if a['late'] == 1 else 'requests are'} past the D02 §06 clock",
                    "why": "Open requests whose response or resolution clock has run out.",
                    "href": "/team/requests",
                }
            )
    for a in assets:
        if a["owed_share"] is not None and a["owed_share"] >= 10:
            out.append(
                {
                    "tag": "Watch",
                    "kind": "watch",
                    "asset": a,
                    "what": f"Open balance is {a['owed_share']:.1f}% of monthly charges",
                    "why": f"{a['owing']} households owe; rule: 10% or more of monthly charges.",
                    "href": "/team/balances",
                }
            )
    for a in assets:
        if a["occupancy"] is not None and a["occupancy"] < 90:
            out.append(
                {
                    "tag": "Watch",
                    "kind": "watch",
                    "asset": a,
                    "what": f"Occupancy is {a['occupancy']:.1f}%",
                    "why": f"{a['units'] - a['occupied']} {a['unit_words']} open; rule: below 90%.",
                    "href": "/team/sites",
                }
            )
    for a in assets:
        if a["unsigned"]:
            out.append(
                {
                    "tag": "Watch",
                    "kind": "watch",
                    "asset": a,
                    "what": f"{a['unsigned']} leases not yet signed on the platform",
                    "why": "Converted leases bill only once signed.",
                    "href": "/team/residents?show=waiting",
                }
            )
    return out


def spark(values: list, width: int = 56, height: int = 18) -> dict | None:
    """Points for an inline trend line, or None when there are too few to mean anything."""
    if len(values) < MIN_MONTH_ENDS:
        return None
    nums = [float(v) for v in values]
    lo, hi = min(nums), max(nums)
    span = (hi - lo) or 1.0
    step = (width - 2) / (len(nums) - 1)
    pts = [(1 + i * step, height - 2 - (v - lo) / span * (height - 5)) for i, v in enumerate(nums)]
    return {
        "w": width,
        "h": height,
        "points": " ".join(f"{x:.1f},{y:.1f}" for x, y in pts),
        "last": pts[-1],
    }


def _market_lines(d: Door, data: dict) -> dict:
    """The market comparison for every asset in view, from each one's own comps."""
    conn, today = d.session.connection(), date.today()
    every = [a for g in data["groups"] for a in g["assets"]]
    ids = [a["id"] for a in every]
    # One grouped query each for all assets, not two per asset (decision 0070).
    subjects = market.subjects(conn, ids, UNIT_TYPES) if ids else {}
    comps = market.comps_many(conn, ids, today) if ids else {}
    assets = [
        {
            "units": a["units"],
            "occupied": a["occupied"],
            "subject": subjects[a["id"]],
            "market": market.market_of(comps.get(a["id"], [])),
        }
        for a in every
    ]
    return compare.market_lines(assets)


@router.get("/portfolio")
def portfolio_page(request: Request, vs: str | None = None):
    basis = compare.basis_of(vs or request.cookies.get(compare.COOKIE))
    with team_door(request) as d:
        ctx = _base(d, "portfolio")
        data = portfolio(d)
        from upp.benchmark import service as bench

        today = data["as_of"].date() if data["as_of"] else date.today()
        bench_gaps = bench.portfolio(
            d.session.connection(),
            d.all_properties,
            today=today,
            unit_types=UNIT_TYPES,
            owed={a["id"]: a["owed"] for g in data["groups"] for a in g["assets"]},
        )["gaps"]
        series = [r["receivable"] for r in data["trend"]]
        first = data["trend"][0]["m"] if data["trend"] else None  # the first month held
        if first is not None:  # its month end: the last day of that month
            first = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        response = page(
            request,
            "team/portfolio.html",
            d,
            **{**ctx, "scope": None},
            **data,
            receivable_spark=spark(series),
            bench_gaps=bench_gaps,
            vs=basis,
            bases=compare.BASES,
            basis_words=compare.BASIS_WORDS,
            cmp=compare.comparisons(
                basis,
                first_month_end=first,
                year=data["totals"]["year"],
                market=_market_lines(d, data) if basis == "market" else None,
            ),
        )
    if vs:
        response.set_cookie(
            compare.COOKIE,
            basis,
            max_age=365 * 86400,
            httponly=True,
            samesite="lax",
            secure=is_production(),
        )
    return response


CSV_COLUMNS = [
    ("Asset", "name"),
    ("Code", "shortcode"),
    ("Class", "class_words"),
    ("Market", "region"),
    ("Units", "units"),
    ("Occupied", "occupied"),
    ("Occupancy %", "occupancy"),
    ("Monthly charges", "monthly_charges"),
    ("Open balance", "owed"),
    ("Receivables net", "receivable"),
    ("Open balance % of charges", "owed_share"),
    ("Households owing", "owing"),
    ("Deposits held", "deposits"),
    ("Operating cash", "cash"),
    ("Income YTD", "income"),
    ("Service open", "open"),
    ("Service past clock", "late"),
    ("Leases signed", "signed"),
    ("Leases unsigned", "unsigned"),
]


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, Decimal):
        return f"{v:.2f}"
    return str(v)


@router.get("/portfolio.csv")
def portfolio_csv(request: Request):
    """Exactly what the assets table shows, one row per asset and a total, filed under the
    portfolio's own name (decision 0016)."""
    import csv
    import io

    with team_door(request) as d:
        data = portfolio(d)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([h for h, _ in CSV_COLUMNS])
    for g in data["groups"]:
        for a in g["assets"]:
            w.writerow([_cell(a[k]) for _, k in CSV_COLUMNS])
    t = data["totals"]
    w.writerow(["Portfolio total", "", "", ""] + [_cell(t.get(k)) for _, k in CSV_COLUMNS[4:]])
    name = f"PortfolioAssets_{date.today().isoformat()}_v01.csv"
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/scope/{target}")
def choose_scope(request: Request, target: str, next: str | None = None):
    """Set the scope the asset screens open to, then go where the caller was headed."""
    with team_door(request) as d:
        if target != "portfolio":
            try:
                chosen = uuid.UUID(target)
            except ValueError as exc:
                raise HTTPException(404, "No such asset.") from exc
            if chosen not in d.all_properties:
                raise HTTPException(404, "No such asset on your account.")
    default = "/team/portfolio" if target == "portfolio" else "/team/community"
    where = next if next and next.startswith("/team") and "//" not in next else default
    response = RedirectResponse(where, status_code=303)
    response.set_cookie(
        SCOPE_COOKIE, target, httponly=True, secure=is_production(), samesite="lax", path="/team"
    )
    return response


RAIL_COOKIE = "upp_rail"


@router.get("/rail")
def toggle_rail(request: Request, next: str | None = None):
    """Show or hide the sidebar (decision 0038), for a browser without script; console.js
    does the same in place. The choice is a display preference only, so the cookie is
    readable by the page script."""
    closed = request.cookies.get(RAIL_COOKIE) == "closed"
    where = next if next and next.startswith("/team") and "//" not in next else "/team/portfolio"
    response = RedirectResponse(where, status_code=303)
    response.set_cookie(
        RAIL_COOKIE,
        "open" if closed else "closed",
        max_age=365 * 86400,
        secure=is_production(),
        samesite="lax",
        path="/team",
    )
    return response


@router.get("/rail/fold")
def fold_rail(request: Request, key: str = "", next: str | None = None):
    """Fold or unfold one sidebar section or one page's sub-pages (decision 0044), for a
    browser without script; console.js does the same in place."""
    where = next if next and next.startswith("/team") and "//" not in next else "/team/portfolio"
    response = RedirectResponse(where, status_code=303)
    response.set_cookie(
        rail.FOLD_COOKIE,
        rail.flip(request.cookies.get(rail.FOLD_COOKIE), key),
        max_age=365 * 86400,
        secure=is_production(),
        samesite="lax",
        path="/team",
    )
    return response


SEARCH_SQL = """
(SELECT 'household' AS kind, a.id::text AS id,
        coalesce(string_agg(concat_ws(' ', p.given_name, p.family_name), ' & '), a.reference)
            AS title,
        concat_ws(' · ', 'Lease ' || a.reference, e.shortcode) AS meta,
        '/team/residents/' || a.id AS href
   FROM agreement.agreement a
   JOIN entity.entity e ON e.id = a.property_id
   LEFT JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee'
   LEFT JOIN identity.party p ON p.id = ap.party_id
  WHERE a.property_id = ANY(:p)
  GROUP BY a.id, a.reference, e.shortcode
 HAVING bool_or(coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name))
        ILIKE :q) OR a.reference ILIKE :q
  LIMIT 25)
UNION ALL
(SELECT 'site', s.id::text, CASE s.space_type WHEN 'lot' THEN 'Home site '
        WHEN 'hotel_room' THEN 'Room ' WHEN 'apartment' THEN 'Apartment '
        WHEN 'retail_suite' THEN 'Suite ' WHEN 'office_suite' THEN 'Suite ' ELSE 'Unit ' END
        || s.code, e.shortcode, '/team/sites/' || s.id
   FROM inventory.space s JOIN entity.entity e ON e.id = s.property_id
  WHERE s.property_id = ANY(:p) AND inventory.is_rentable(s.space_type)
    AND s.space_type NOT IN ('amenity', 'event_space') AND s.retired_at IS NULL
    AND (s.code ILIKE :q OR ('home site ' || s.code) ILIKE :q OR coalesce(s.name, '') ILIKE :q)
  ORDER BY s.code LIMIT 25)
UNION ALL
(SELECT 'request', i.id::text, i.summary,
        concat_ws(' · ', e.shortcode, initcap(replace(i.status::text, '_', ' '))),
        '/team/requests/' || i.id
   FROM service.service_issue i JOIN entity.entity e ON e.id = i.property_id
  WHERE i.property_id = ANY(:p) AND (i.summary ILIKE :q OR i.their_words ILIKE :q)
  ORDER BY i.reported_at DESC LIMIT 25)
UNION ALL
(SELECT 'asset', e.id::text, coalesce(e.display_name, e.legal_name), e.shortcode,
        '/team/scope/' || e.id
   FROM entity.entity e
  WHERE e.id = ANY(:p) AND (coalesce(e.display_name, e.legal_name) ILIKE :q
        OR e.shortcode ILIKE :q))
"""

KIND_WORDS = {
    "asset": "Assets",
    "household": "Households",
    "site": "Home sites",
    "request": "Service requests",
}


@router.get("/search")
def search(request: Request, q: str = ""):
    """One search across the caller's whole portfolio: assets, households, home sites and
    service requests. Row-level security decides what can be found."""
    q = q.strip()[:80]
    with team_door(request) as d:
        ctx = _base(d, "search")
        hits = []
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            hits = [dict(r) for r in d.rows(SEARCH_SQL, p=d.all_properties, q=like)]
        grouped = [
            {"kind": k, "words": w, "hits": [h for h in hits if h["kind"] == k]}
            for k, w in KIND_WORDS.items()
        ]
        return page(
            request,
            "team/search.html",
            d,
            **ctx,
            q=q,
            grouped=[g for g in grouped if g["hits"]],
            found=len(hits),
        )
