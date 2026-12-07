"""Detail screens for the team console (decision 0012): the community, its home sites, each
household's statement and lease, and the open balance, each one a record the team member
can drill into from any list or figure that names it.

Every figure on these screens is the ledger's own: balances come from the journal, not from
a cached column, so a figure on a detail screen always agrees with the list that led to it.
Every screen runs under the caller's row-level security, like the rest of the console."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text

from upp.web.core import Door, form_of, go, page
from upp.web.team import (
    RESIDENTS_SQL,
    STATUS_WORDS,
    _agreement_or_404,
    _base,
    properties,
    residents,
    team_door,
)

# Rent Manager carried some unit types over unnamed ("#Lot"); show them as not on file,
# never as "lot" (resident vocabulary is "home site").
SITE_KIND = (
    "CASE WHEN c.name LIKE '#%' OR lower(c.name) = 'lot' THEN 'Type not on file' ELSE c.name END"
)

router = APIRouter(prefix="/team")

ZERO = Decimal(0)

ASSET_CLASS_WORDS = {
    "manufactured_housing": "Manufactured housing community",
    "multifamily": "Multifamily community",
    "mixed_use": "Mixed-use property",
    "hospitality": "Hospitality property",
}

VERSION_WORDS = {"original": "Original lease", "renewal": "Renewal", "amendment": "Amendment"}

MOVE_WORDS = {"notice": "Notice given", "move_in": "Moved in", "move_out": "Moved out"}


def _prop_or_404(d: Door, property_id: uuid.UUID | None = None) -> dict:
    props = properties(d)
    if not props:
        raise HTTPException(404, "No community on your account.")
    if property_id is None:
        return props[0]
    for p in props:
        if p["id"] == property_id:
            return p
    raise HTTPException(404, "No such community on your account.")


# The community ------------------------------------------------------------------------------


UTILITY_WORDS = {
    "community_billed": "Billed by the community",
    "submetered": "Submetered",
    "resident_direct": "Resident pays the provider",
    "included": "Included in rent",
    "not_available": "Not available",
}
UTILITIES = [
    ("water", "Water"),
    ("sewer", "Sewer"),
    ("electric", "Electric"),
    ("gas", "Gas"),
    ("trash", "Trash"),
]
TENURE_BANDS = [
    (0, 1, "Under a year"),
    (1, 5, "1 to 5 years"),
    (5, 10, "5 to 10 years"),
    (10, 20, "10 to 20 years"),
    (20, 200, "20 years or more"),
]
INCOME_TYPES = ("OPERATING_REVENUE", "NON_OPERATING_REVENUE")
EXPENSE_TYPES = ("OPERATING_EXPENSE", "DIRECT_EXPENSE", "OVERHEAD_EXPENSE", "OTHER_EXPENSE")


def _community(d: Door, prop: dict) -> dict:
    """The community's particulars and its figures, all from the record of truth
    (decision 0014). Every section traces to what the cohort shows on a community record,
    or to a canon standard where the cohort shows nothing."""
    today = _today_at(prop)
    profile = dict(
        d.row(
            "SELECT e.shortcode, e.legal_name, e.display_name, e.formed_on, pp.* "
            "FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id "
            "WHERE e.id = :p",
            p=prop["id"],
        )
    )
    profile["address_on_file"] = profile["address_line1"] != "On file"
    owners = d.rows(
        "SELECT coalesce(e.display_name, e.legal_name) AS name, e.shortcode, o.percentage "
        "FROM entity.ownership o JOIN entity.entity e ON e.id = o.parent_id "
        "WHERE o.child_id = :p AND o.valid @> current_date ORDER BY o.percentage DESC",
        p=prop["id"],
    )
    sites = d.rows(
        f"SELECT c.code, {SITE_KIND} AS name, count(s.id) AS total, "
        "count(s.id) FILTER (WHERE EXISTS (SELECT 1 FROM inventory.occupancy_claim oc "
        " WHERE oc.space_id = s.id AND oc.released_at IS NULL AND oc.during @> now())) "
        " AS occupied "
        "FROM inventory.space_category c JOIN inventory.space s ON s.category_id = c.id "
        "AND s.retired_at IS NULL WHERE c.property_id = :p AND c.retired_at IS NULL "
        "GROUP BY c.code, c.name ORDER BY 2",
        p=prop["id"],
    )
    site_map = sorted(
        (dict(r) for r in d.rows(SITES_SQL, props=[prop["id"]])),
        key=lambda r: _site_key(r["code"]),
    )
    homes = d.row(
        "SELECT count(*) AS placed, count(*) FILTER (WHERE h.owner_entity_id IS NOT NULL) "
        "AS community_owned, count(*) FILTER (WHERE h.owner_party_id IS NOT NULL) "
        "AS resident_owned FROM inventory.home_placement hp JOIN inventory.home h "
        "ON h.id = hp.home_id JOIN inventory.space s ON s.id = hp.lot_id "
        "WHERE s.property_id = :p AND hp.valid @> current_date",
        p=prop["id"],
    )
    books = d.row(
        "SELECT "
        " coalesce(sum(signed_amount) FILTER (WHERE account_type = 'RECEIVABLE'), 0) "
        "   AS receivable, "
        " coalesce(sum(signed_amount) FILTER (WHERE account_type = 'BANK'), 0) AS cash, "
        " -coalesce(sum(signed_amount) FILTER (WHERE account_type::text = ANY(:inc) "
        "   AND transaction_date >= :y), 0) AS income, "
        " coalesce(sum(signed_amount) FILTER (WHERE account_type::text = ANY(:exp) "
        "   AND transaction_date >= :y), 0) AS expense "
        "FROM ledger.journal_line WHERE entity_id = :p",
        p=prop["id"],
        inc=list(INCOME_TYPES),
        exp=list(EXPENSE_TYPES),
        y=date(today.year, 1, 1),
    )
    income_lines = d.rows(
        "SELECT acc.name, -sum(j.signed_amount) AS amount FROM ledger.journal_line j "
        "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.entity_id = :p "
        "AND j.account_type::text = ANY(:inc) AND j.transaction_date >= :y "
        "GROUP BY acc.name HAVING sum(j.signed_amount) <> 0 ORDER BY 2 DESC LIMIT 5",
        p=prop["id"],
        inc=list(INCOME_TYPES),
        y=date(today.year, 1, 1),
    )
    deposits = d.value(
        "SELECT -coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.property_id = :p "
        "AND lower(acc.name) = 'security deposits held'",
        p=prop["id"],
    )
    rent_roll = d.value(
        "SELECT coalesce(sum(cs.amount), 0) FROM agreement.charge_schedule cs "
        "JOIN agreement.agreement a ON a.id = cs.agreement_id WHERE a.property_id = :p "
        "AND a.status NOT IN ('ended', 'cancelled') AND cs.frequency = 'monthly' "
        "AND cs.effective @> current_date",
        p=prop["id"],
    )
    leases = {
        r["status"]: r["n"]
        for r in d.rows(
            "SELECT status, count(*) AS n FROM agreement.agreement WHERE property_id = :p "
            "AND type = 'lot_lease' GROUP BY status",
            p=prop["id"],
        )
    }
    since = [r["lower_at"].date() for r in site_map if r["agreement_id"] and r["lower_at"]]
    years = [(today - s).days / 365.25 for s in since]
    tenure = [
        {"label": label, "count": sum(1 for y in years if lo <= y < hi)}
        for lo, hi, label in TENURE_BANDS
    ]
    service = d.row(
        "SELECT count(*) FILTER (WHERE i.status IN ('open', 'responded')) AS open, "
        "count(*) FILTER (WHERE i.reported_at >= now() - interval '90 days') AS recent, "
        "count(*) FILTER (WHERE i.response_due IS NOT NULL AND (i.responded_at IS NOT NULL "
        " OR c.response_late)) AS clocked, "
        "count(*) FILTER (WHERE i.response_due IS NOT NULL AND i.responded_at IS NOT NULL "
        " AND NOT c.response_late) AS met "
        "FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id "
        "WHERE i.property_id = :p",
        p=prop["id"],
    )
    team = d.rows(
        "SELECT concat_ws(' ', p.given_name, p.family_name) AS name, lower(r.valid) AS since "
        "FROM identity.party_role r JOIN identity.party p ON p.id = r.party_id "
        "WHERE r.entity_id = :p AND r.role = 'team_member' AND r.valid @> now() "
        "ORDER BY lower(r.valid)",
        p=prop["id"],
    )
    documents = d.rows(
        "SELECT d.id, d.title, d.filed_at, rc.category AS kind FROM governance.document d "
        "LEFT JOIN governance.retention_class rc ON rc.code = d.retention_class "
        "WHERE d.entity_id = :p AND d.status = 'active' ORDER BY d.filed_at DESC LIMIT 6",
        p=prop["id"],
    )
    document_count = d.value(
        "SELECT count(*) FROM governance.document WHERE entity_id = :p AND status = 'active'",
        p=prop["id"],
    )
    total = sum(s["total"] for s in sites)
    occupied = sum(s["occupied"] for s in sites)
    return {
        "profile": profile,
        "owners": owners,
        "sites": sites,
        "site_map": site_map,
        "homes": homes,
        "total": total,
        "occupied": occupied,
        "vacant": total - occupied,
        "occupancy": (Decimal(occupied) / total * 100) if total else ZERO,
        "receivable": books["receivable"],
        "cash": books["cash"],
        "income": books["income"],
        "expense": books["expense"],
        "noi": books["income"] - books["expense"],
        "income_lines": income_lines,
        "year": today.year,
        "deposits": deposits,
        "rent_roll": rent_roll,
        "per_site": (rent_roll / occupied) if occupied else ZERO,
        "leases": leases,
        "tenure": tenure,
        "tenure_avg": (sum(years) / len(years)) if years else None,
        "tenure_long": max(years) if years else None,
        "service": service,
        "team": team,
        "documents": documents,
        "document_count": document_count,
        "utilities": [(k, label, profile[k]) for k, label in UTILITIES],
        "any_utility": any(profile[k] for k, _ in UTILITIES),
        "utility_words": UTILITY_WORDS,
        "class_words": ASSET_CLASS_WORDS[profile["primary_asset_class"]],
    }


def _today_at(prop: dict) -> date:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(prop["time_zone"])).date()


@router.get("/community")
def community(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        c = _community(d, prop)
        owing = residents(d, show="owing")
        owed = sum((r["balance"] for r in owing), ZERO)
        return page(
            request,
            "team/community.html",
            d,
            **_base(d, "community"),
            c=c,
            top_owing=owing[:5],
            owing_count=len(owing),
            owed=owed,
            owed_months=(owed / c["rent_roll"]) if c["rent_roll"] else None,
            status_words=STATUS_WORDS,
        )


@router.get("/community/edit")
def community_edit(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        c = _community(d, prop)
        return page(
            request,
            "team/community_edit.html",
            d,
            **_base(d, "community"),
            c=c,
            utility_choices=list(UTILITY_WORDS.items()),
            problem=request.query_params.get("problem"),
        )


@router.post("/community/edit")
async def community_save(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)

        def text_or_none(key, limit=200):
            v = (form.get(key) or "").strip()
            return v[:limit] if v else None

        def number(key, kind):
            v = (form.get(key) or "").replace(",", "").strip()
            if not v:
                return None
            try:
                return kind(v)
            except (ValueError, ArithmeticError):
                raise _Problem from None

        try:
            year = number("opened_year", int)
            acres = number("acreage", Decimal)
            if year is not None and not 1800 <= year <= 2200:
                raise _Problem
            if acres is not None and acres <= 0:
                raise _Problem
            website = text_or_none("website")
            if website and not website.startswith("https://"):
                website = "https://" + website.removeprefix("http://")
        except _Problem:
            return go("/team/community/edit?problem=number")
        address = {
            k: text_or_none(k)
            for k in ("address_line1", "address_line2", "locality", "postal_code")
        }
        values = {
            **{k: v for k, v in address.items() if k != "address_line2" and v},
            "address_line2": address["address_line2"],
            "opened_year": year,
            "acreage": acres,
            "age_qualified": {"yes": True, "no": False}.get(form.get("age_qualified") or ""),
            "office_phone": text_or_none("office_phone", 40),
            "website": website,
            "description": text_or_none("description", 2000),
            "amenities": [
                a.strip()
                for a in (form.get("amenities") or "").replace("\r", "").split("\n")
                if a.strip()
            ][:40],
        }
        for key, _ in UTILITIES:
            v = form.get(key) or ""
            values[key] = v if v in UTILITY_WORDS else None
        sets = ", ".join(
            f"{k} = CAST(:{k} AS inventory.utility_service)"
            if k in dict(UTILITIES)
            else f"{k} = :{k}"
            for k in values
        )
        d.session.execute(
            text(
                f"UPDATE inventory.property_profile SET {sets}, profile_updated_at = now() "
                "WHERE entity_id = :p"
            ),
            {**values, "p": prop["id"]},
        )
    return go("/team/community", "profile_saved")


class _Problem(Exception):
    pass


@router.get("/community/books")
def books(request: Request):
    """The trial balance: every account with a balance, by type, from the journal."""
    with team_door(request) as d:
        prop = _prop_or_404(d)
        rows = d.rows(
            "SELECT acc.name, j.account_type::text AS type, sum(j.signed_amount) AS balance "
            "FROM ledger.journal_line j JOIN ledger.account acc ON acc.id = j.account_id "
            "WHERE j.entity_id = :p GROUP BY acc.name, j.account_type "
            "HAVING sum(j.signed_amount) <> 0 ORDER BY j.account_type, acc.name",
            p=prop["id"],
        )
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(TYPE_GROUP.get(r["type"], "Other"), []).append(r)
        ordered = [(g, groups[g]) for g in GROUP_ORDER if g in groups]
        debits = sum((r["balance"] for r in rows if r["balance"] > 0), ZERO)
        credits = -sum((r["balance"] for r in rows if r["balance"] < 0), ZERO)
        return page(
            request,
            "team/books.html",
            d,
            **_base(d, "community"),
            groups=ordered,
            debits=debits,
            credits=credits,
            accounts=len(rows),
        )


TYPE_GROUP = {
    "BANK": "Assets",
    "RECEIVABLE": "Assets",
    "CURRENT_ASSET": "Assets",
    "NON_CURRENT_ASSET": "Assets",
    "INVENTORY": "Assets",
    "CONTRA_ASSET": "Assets",
    "PAYABLE": "Liabilities",
    "CURRENT_LIABILITY": "Liabilities",
    "NON_CURRENT_LIABILITY": "Liabilities",
    "CONTROL": "Liabilities",
    "EQUITY": "Equity",
    "RECONCILIATION": "Equity",
    "OPERATING_REVENUE": "Income",
    "NON_OPERATING_REVENUE": "Income",
    "OPERATING_EXPENSE": "Expenses",
    "DIRECT_EXPENSE": "Expenses",
    "OVERHEAD_EXPENSE": "Expenses",
    "OTHER_EXPENSE": "Expenses",
}
GROUP_ORDER = ["Assets", "Liabilities", "Equity", "Income", "Expenses", "Other"]


# The open balance ---------------------------------------------------------------------------


@router.get("/balances")
def balances(request: Request, q: str = ""):
    """The open balance, from the ledger's receivable total down to each household, with
    every cent between the two named."""
    with team_door(request) as d:
        _prop_or_404(d)
        everyone = [dict(r) for r in d.rows(RESIDENTS_SQL, props=d.team_properties)]
        owing = sorted((r for r in everyone if r["balance"] > 0), key=lambda r: -r["balance"])
        credit = [r for r in everyone if r["balance"] < 0]
        owed = sum((r["balance"] for r in owing), ZERO)
        former = [r for r in owing if not r["site"] or r["status"] == "ended"]
        former_owed = sum((r["balance"] for r in former), ZERO)
        credits = sum((r["balance"] for r in credit), ZERO)
        receivable = d.value(
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
            "WHERE property_id = ANY(:p) AND account_type = 'RECEIVABLE'",
            p=d.team_properties,
        )
        unassigned = receivable - owed - credits
        largest = owing[0]["balance"] if owing else ZERO
        shown = owing
        if q.strip():
            needle = q.strip().casefold()
            shown = [
                r
                for r in owing
                if needle in r["names"].casefold()
                or needle in (r["site"] or "").casefold()
                or needle in r["reference"].casefold()
            ]
        bands = _bands(owing)
        return page(
            request,
            "team/balances.html",
            d,
            **_base(d, "residents"),
            owing=shown,
            count=len(owing),
            owed=owed,
            credits=credits,
            credit_count=len(credit),
            former_count=len(former),
            former_owed=former_owed,
            receivable=receivable,
            unassigned=unassigned,
            largest=largest,
            bands=bands,
            q=q,
            status_words=STATUS_WORDS,
        )


BANDS = [
    (Decimal("5000"), "$5,000 and over"),
    (Decimal("1000"), "$1,000 to $4,999"),
    (Decimal("250"), "$250 to $999"),
    (Decimal("0.01"), "Under $250"),
]


def _bands(owing: list[dict]) -> list[dict]:
    out = []
    for i, (floor, label) in enumerate(BANDS):
        ceiling = BANDS[i - 1][0] if i else None
        rows = [
            r
            for r in owing
            if r["balance"] >= floor and (ceiling is None or r["balance"] < ceiling)
        ]
        out.append(
            {"label": label, "count": len(rows), "total": sum((r["balance"] for r in rows), ZERO)}
        )
    return out


# Home sites ---------------------------------------------------------------------------------

SITES_SQL = """
SELECT s.id, s.code, s.name, __SITE_KIND__ AS kind, c.code AS kind_code,
       oc.agreement_id, oc.lower_at,
       a.status, a.reference,
       coalesce((SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & '
                                   ORDER BY ap.id)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = a.id AND ap.role = 'lessee'), '') AS names,
       coalesce((SELECT sum(cs.amount) FROM agreement.charge_schedule cs
                  WHERE cs.agreement_id = a.id AND cs.frequency = 'monthly'
                    AND cs.effective @> current_date), 0) AS monthly,
       coalesce((SELECT sum(j.signed_amount) FROM ledger.journal_line j
                  WHERE j.agreement_id = a.id AND j.account_type = 'RECEIVABLE'), 0) AS balance,
       (SELECT h.id FROM inventory.home_placement hp JOIN inventory.home h ON h.id = hp.home_id
         WHERE hp.lot_id = s.id AND hp.valid @> current_date LIMIT 1) AS home_id
  FROM inventory.space s
  JOIN inventory.space_category c ON c.id = s.category_id
  LEFT JOIN LATERAL (
       SELECT x.agreement_id, lower(x.during) AS lower_at FROM inventory.occupancy_claim x
        WHERE x.space_id = s.id AND x.released_at IS NULL AND x.during @> now()
        ORDER BY lower(x.during) DESC LIMIT 1) oc ON true
  LEFT JOIN agreement.agreement a ON a.id = oc.agreement_id
 WHERE s.property_id = ANY(:props) AND s.space_type = 'lot' AND s.retired_at IS NULL
""".replace("__SITE_KIND__", SITE_KIND)


def _site_key(code: str) -> tuple:
    """Natural order for site codes: 2 before 10, letters after numbers."""
    digits = "".join(ch for ch in code if ch.isdigit())
    return (int(digits) if digits else 10**9, code)


@router.get("/sites")
def site_list(request: Request, q: str = "", show: str = "all", kind: str = ""):
    with team_door(request) as d:
        rows = [dict(r) for r in d.rows(SITES_SQL, props=d.team_properties)]
        kinds = sorted({(r["kind_code"], r["kind"]) for r in rows}, key=lambda k: k[1])
        total, occupied = len(rows), sum(1 for r in rows if r["agreement_id"])
        if kind:
            rows = [r for r in rows if r["kind_code"] == kind]
        if show == "occupied":
            rows = [r for r in rows if r["agreement_id"]]
        elif show == "vacant":
            rows = [r for r in rows if not r["agreement_id"]]
        if q.strip():
            needle = q.strip().casefold()
            rows = [
                r for r in rows if needle in r["code"].casefold() or needle in r["names"].casefold()
            ]
        rows.sort(key=lambda r: _site_key(r["code"]))
        return page(
            request,
            "team/sites.html",
            d,
            **_base(d, "sites"),
            rows=rows,
            q=q,
            show=show,
            kind=kind,
            kinds=kinds,
            total=total,
            occupied=occupied,
            status_words=STATUS_WORDS,
        )


@router.get("/sites/{space_id}")
def site_detail(request: Request, space_id: uuid.UUID):
    with team_door(request) as d:
        s = d.row(SITES_SQL + " AND s.id = :s", props=d.team_properties, s=space_id)
        if s is None:
            raise HTTPException(404, "No such home site at your community.")
        s = dict(s)
        prop = next(
            p
            for p in properties(d)
            if p["id"]
            == d.value("SELECT property_id FROM inventory.space WHERE id = :s", s=space_id)
        )
        charges = []
        if s["agreement_id"]:
            charges = d.rows(
                "SELECT code, description, amount FROM agreement.charge_schedule "
                "WHERE agreement_id = :a AND frequency = 'monthly' "
                "AND effective @> current_date ORDER BY amount DESC",
                a=s["agreement_id"],
            )
        home = None
        if s["home_id"]:
            home = d.row(
                "SELECT h.*, hp.valid, coalesce(concat_ws(' ', p.given_name, p.family_name), "
                "e.display_name, e.legal_name) AS owner FROM inventory.home h "
                "JOIN inventory.home_placement hp ON hp.home_id = h.id AND hp.lot_id = :s "
                "AND hp.valid @> current_date "
                "LEFT JOIN identity.party p ON p.id = h.owner_party_id "
                "LEFT JOIN entity.entity e ON e.id = h.owner_entity_id WHERE h.id = :h",
                s=space_id,
                h=s["home_id"],
            )
        history = d.rows(
            "SELECT oc.agreement_id, lower(oc.during) AS from_at, upper(oc.during) AS to_at, "
            "oc.released_at, oc.reason::text AS reason, a.reference, a.status, "
            "coalesce((SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & ') "
            " FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
            " WHERE ap.agreement_id = a.id AND ap.role = 'lessee'), '') AS names "
            "FROM inventory.occupancy_claim oc LEFT JOIN agreement.agreement a "
            "ON a.id = oc.agreement_id WHERE oc.space_id = :s ORDER BY lower(oc.during) DESC",
            s=space_id,
        )
        requests = d.rows(
            "SELECT i.id, i.summary, i.status, i.reported_at FROM service.service_issue i "
            "WHERE i.space_id = :s OR i.agreement_id IN (SELECT agreement_id FROM "
            "agreement.agreement_space WHERE space_id = :s) ORDER BY i.reported_at DESC LIMIT 8",
            s=space_id,
        )
        neighbors = sorted(
            (
                dict(r)
                for r in d.rows(
                    "SELECT id, code FROM inventory.space WHERE property_id = :p "
                    "AND space_type = 'lot' AND retired_at IS NULL",
                    p=prop["id"],
                )
            ),
            key=lambda r: _site_key(r["code"]),
        )
        at = next(i for i, r in enumerate(neighbors) if r["id"] == space_id)
        return page(
            request,
            "team/site.html",
            d,
            **_base(d, "sites"),
            s=s,
            tz=prop["time_zone"],
            charges=charges,
            home=home,
            history=history,
            requests=requests,
            prev=neighbors[at - 1] if at > 0 else None,
            next=neighbors[at + 1] if at + 1 < len(neighbors) else None,
            status_words=STATUS_WORDS,
        )


# A household's statement and lease ----------------------------------------------------------


def statement_lines(d: Door, agreement_id: uuid.UUID) -> list[dict]:
    """Every receivable posting on the lease, oldest first, with the running balance. The
    opening balance carried over at conversion is a line of its own, never folded away."""
    rows = d.rows(
        "SELECT t.id, t.transaction_date AS at, t.narration, sum(j.signed_amount) AS amount, "
        "(SELECT c.code FROM ledger.charge c WHERE c.transaction_id = t.id LIMIT 1) AS code, "
        "(SELECT c.description FROM ledger.charge c WHERE c.transaction_id = t.id LIMIT 1) "
        " AS charge_what, "
        "(SELECT p.method FROM ledger.payment p WHERE p.transaction_id = t.id) AS method, "
        "(SELECT p.reference FROM ledger.payment p WHERE p.transaction_id = t.id) AS ref "
        "FROM ledger.journal_line j JOIN ledger.transaction t ON t.id = j.transaction_id "
        "WHERE j.agreement_id = :a AND j.account_type = 'RECEIVABLE' "
        "GROUP BY t.id, t.transaction_date, t.narration ORDER BY t.transaction_date, t.id",
        a=agreement_id,
    )
    running = ZERO
    out = []
    for r in rows:
        running += r["amount"]
        out.append({**dict(r), "running": running})
    return out


@router.get("/residents/{agreement_id}/statement")
def statement(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        a = _agreement_or_404(d, agreement_id)
        lines = statement_lines(d, agreement_id)
        return page(
            request,
            "team/statement.html",
            d,
            **_base(d, "residents"),
            a=a,
            lines=list(reversed(lines)),
            charged=sum((x["amount"] for x in lines if x["amount"] > 0), ZERO),
            paid=-sum((x["amount"] for x in lines if x["amount"] < 0), ZERO),
            status_words=STATUS_WORDS,
        )


@router.get("/residents/{agreement_id}/lease")
def lease_detail(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        a = _agreement_or_404(d, agreement_id)
        prop = next(p for p in properties(d) if p["id"] == a["property_id"])
        record = d.row("SELECT * FROM agreement.agreement WHERE id = :a", a=agreement_id)
        site = d.row(
            f"SELECT sp.id, sp.code, {SITE_KIND} AS kind, lower(oc.during) AS since "
            "FROM agreement.agreement_space x JOIN inventory.space sp ON sp.id = x.space_id "
            "JOIN inventory.space_category c ON c.id = sp.category_id "
            "JOIN inventory.occupancy_claim oc ON oc.id = x.claim_id "
            "WHERE x.agreement_id = :a ORDER BY sp.code LIMIT 1",
            a=agreement_id,
        )
        versions = d.rows(
            "SELECT v.id, v.version, v.kind::text AS kind, lower(v.term) AS starts, "
            "upper(v.term) AS ends, v.month_to_month, v.notice_days, v.document_id, "
            "doc.title AS doc_title, doc.filed_at FROM agreement.term_version v "
            "LEFT JOIN governance.document doc ON doc.id = v.document_id "
            "WHERE v.agreement_id = :a ORDER BY v.version DESC",
            a=agreement_id,
        )
        current = versions[0] if versions else None
        signers = d.rows(
            "SELECT p.id, concat_ws(' ', p.given_name, p.family_name) AS name, "
            "lower(ap.valid) AS since, s.signed_at, s.method FROM agreement.agreement_party ap "
            "JOIN identity.party p ON p.id = ap.party_id LEFT JOIN agreement.signature s "
            "ON s.party_id = p.id AND s.term_version_id = :v "
            "WHERE ap.agreement_id = :a AND ap.role = 'lessee' ORDER BY ap.id",
            a=agreement_id,
            v=current["id"] if current else None,
        )
        schedule = d.rows(
            "SELECT code, description, amount, frequency::text AS frequency, due_day, "
            "ledger_account, lower(effective) AS starts, upper(effective) AS ends, "
            "effective @> current_date AS in_force FROM agreement.charge_schedule "
            "WHERE agreement_id = :a ORDER BY (effective @> current_date) DESC, "
            "lower(effective) DESC, amount DESC",
            a=agreement_id,
        )
        moves = d.rows(
            "SELECT kind, occurs_on, departure_type::text AS departure_type, note "
            "FROM agreement.move_event WHERE agreement_id = :a ORDER BY occurs_on",
            a=agreement_id,
        )
        renewals = d.rows(
            "SELECT expires_on, outreach_due, decision_due, offered_on, decision "
            "FROM agreement.renewal_offer WHERE agreement_id = :a ORDER BY expires_on DESC",
            a=agreement_id,
        )
        documents = documents_for(d, agreement_id)
        in_force = [c for c in schedule if c["in_force"]]
        return page(
            request,
            "team/lease.html",
            d,
            **_base(d, "residents"),
            a=a,
            record=record,
            tz=prop["time_zone"],
            site=site,
            versions=versions,
            current=current,
            signers=signers,
            schedule=schedule,
            in_force=in_force,
            monthly=sum((c["amount"] for c in in_force if c["frequency"] == "monthly"), ZERO),
            moves=moves,
            renewals=renewals,
            documents=documents,
            status_words=STATUS_WORDS,
            version_words=VERSION_WORDS,
            move_words=MOVE_WORDS,
        )


def documents_for(d: Door, agreement_id: uuid.UUID) -> list:
    """Documents filed against the lease, its term versions and its parties' signatures."""
    return d.rows(
        "SELECT DISTINCT doc.id, doc.title, doc.media_type, doc.byte_size, doc.filed_at, "
        "doc.shortcode FROM governance.document doc "
        "WHERE doc.status = 'active' AND (doc.id IN (SELECT document_id FROM "
        "governance.document_link WHERE table_name = 'agreement.agreement' "
        "AND record_id = :a) OR doc.id IN (SELECT document_id FROM agreement.term_version "
        "WHERE agreement_id = :a AND document_id IS NOT NULL)) ORDER BY doc.filed_at DESC",
        a=agreement_id,
    )


@router.get("/documents/{document_id}")
def document(request: Request, document_id: uuid.UUID, back: str = ""):
    """A filed document, as filed, to a team member whose community it belongs to. A filed
    lease (HTML) is shown inside the console's frame with its fingerprint; anything else is
    sent as its bytes."""
    with team_door(request) as d:
        doc = d.row(
            "SELECT doc.media_type, doc.title, doc.sha256, doc.filed_at, doc.shortcode, "
            "c.content FROM governance.document doc JOIN governance.document_content c "
            "ON c.document_id = doc.id WHERE doc.id = :i",
            i=document_id,
        )
        if doc is None:
            raise HTTPException(404, "No such document on your account.")
        if doc["media_type"] == "text/html":
            return page(
                request,
                "team/document.html",
                d,
                doc=doc,
                content=bytes(doc["content"]).decode("utf-8"),
                back=back if back.startswith("/team/") else "/team",
            )
        body, media, title = bytes(doc["content"]), doc["media_type"], doc["title"]
    return Response(
        body,
        media_type=media,
        headers={"Content-Disposition": f'inline; filename="{_safe(title)}"'},
    )


def _safe(title: str) -> str:
    return "".join(ch if ch.isalnum() or ch in " .-_" else "_" for ch in title)[:80]


def household(d: Door, agreement_id: uuid.UUID) -> list[dict]:
    """The people on the lease and the ways to reach them that the team may see."""
    people = [
        dict(r)
        for r in d.rows(
            "SELECT p.id, concat_ws(' ', p.given_name, p.family_name) AS name, "
            "p.preferred_name, ap.role::text AS role, lower(ap.valid) AS since "
            "FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
            "WHERE ap.agreement_id = :a AND (upper_inf(ap.valid) OR upper(ap.valid) > "
            "current_date) ORDER BY ap.role, ap.id",
            a=agreement_id,
        )
    ]
    for person in people:
        person["contacts"] = d.rows(
            "SELECT channel::text AS channel, value, verified_at FROM identity.contact_point "
            "WHERE party_id = :p AND retired_at IS NULL ORDER BY channel",
            p=person["id"],
        )
    return people


def site_of(d: Door, agreement_id: uuid.UUID):
    return d.row(
        f"SELECT sp.id, sp.code, {SITE_KIND} AS kind, lower(oc.during) AS since "
        "FROM agreement.agreement_space x "
        "JOIN inventory.space sp ON sp.id = x.space_id JOIN inventory.space_category c "
        "ON c.id = sp.category_id JOIN inventory.occupancy_claim oc ON oc.id = x.claim_id "
        "WHERE x.agreement_id = :a ORDER BY sp.code LIMIT 1",
        a=agreement_id,
    )


def lease_summary(d: Door, agreement_id: uuid.UUID):
    return d.row(
        "SELECT v.version, v.kind::text AS kind, lower(v.term) AS starts, upper(v.term) AS ends, "
        "v.month_to_month FROM agreement.current_version(:a) v",
        a=agreement_id,
    )


def first_date(lines: list[dict]) -> date | None:
    return lines[0]["at"].date() if lines else None
