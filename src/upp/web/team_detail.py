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

from upp.agreement.promise import STATUS_WORDS as PROMISE_WORDS
from upp.agreement.promise import current as current_promise
from upp.agreement.promise import promises as promises_for
from upp.agreement.promise import status_of
from upp.fairhousing import service as fh
from upp.ledger.books import NOI_EXCLUDED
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
from upp.web.vocab import SPACE_WORDS, units_word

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


# Which feature owns each kind of filed document (owner's ruling 2026-12-10, decision 0073):
# a team member opens a document only with View on that feature, not merely by holding its
# link. A document of no known kind belongs to the property record.
DOCUMENT_FEATURE_SQL = (
    "CASE WHEN EXISTS (SELECT 1 FROM agreement.term_version tv WHERE tv.document_id = {d}) "
    "OR EXISTS (SELECT 1 FROM governance.document_link l WHERE l.document_id = {d} "
    "AND l.table_name = 'agreement.agreement') THEN 'leasing.leases' "
    "WHEN EXISTS (SELECT 1 FROM governance.document_link l WHERE l.document_id = {d} "
    "AND l.table_name = 'close.run') THEN 'acct.close' "
    "WHEN EXISTS (SELECT 1 FROM ledger.bank_statement b WHERE b.source_document = {d}) "
    "THEN 'acct.bank_rec' "
    "WHEN EXISTS (SELECT 1 FROM parallel.run r WHERE r.source_document = {d}) "
    "THEN 'acct.trial_balance' "
    "WHEN EXISTS (SELECT 1 FROM ledger.deposit x WHERE x.statement_document = {d}) "
    "THEN 'acct.deposits' "
    "WHEN EXISTS (SELECT 1 FROM service.inspection i WHERE i.report_document = {d}) "
    "THEN 'service.inspections' "
    "WHEN EXISTS (SELECT 1 FROM service.incident i WHERE i.report_document = {d}) "
    "THEN 'service.incidents' "
    # A file kept in a record's More Details (decision 0076) belongs to that record's feature.
    "ELSE coalesce((SELECT CASE l.table_name WHEN 'identity.party' THEN 'residents.households' "
    "WHEN 'leasing.prospect' THEN 'leasing.prospects' WHEN 'service.vendor' THEN "
    "'service.vendors' WHEN 'agreement.legal_matter' THEN 'residents.legal' WHEN "
    "'inventory.home' THEN 'units.homes' WHEN 'service.service_issue' THEN 'service.requests' "
    "WHEN 'inventory.equipment' THEN 'units.equipment' WHEN 'inventory.space' THEN "
    "'units.sites' WHEN 'inventory.space_category' THEN 'units.types' WHEN 'ledger.account' "
    "THEN 'acct.journal' WHEN 'ledger.transaction' THEN 'acct.journal' END FROM "
    "governance.document_link l WHERE l.document_id = {d} LIMIT 1), 'portfolio.properties') END"
)


def openable(d: Door, docs: list) -> list:
    """The documents among `docs` (each carrying `feature`) that the caller may open."""
    return [doc for doc in docs if d.can(doc["feature"])]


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
# Net operating income takes operating revenue and operating expense only; non-operating
# income and other expense fall below it, into net income (decision 0081).
# Depreciation and impairment are operating expenses in the GAAP income statement but are
# left out of NOI, which is before them (decision 0083).
INCOME_TYPES = ("OPERATING_REVENUE",)
EXPENSE_TYPES = ("OPERATING_EXPENSE", "DIRECT_EXPENSE", "OVERHEAD_EXPENSE")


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
        "AND NOT EXISTS (SELECT 1 FROM amenity.amenity am WHERE am.category_id = c.id) "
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
        "   AND transaction_date >= :y AND account_id NOT IN (SELECT id FROM ledger.account "
        "   WHERE lower(name) = ANY(:nx))), 0) AS expense "
        "FROM ledger.journal_line WHERE entity_id = :p",
        p=prop["id"],
        nx=list(NOI_EXCLUDED),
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
        "AND cs.code NOT LIKE 'amenity\\_%' "
        "AND cs.effective @> current_date",
        p=prop["id"],
    )
    leases = {
        r["status"]: r["n"]
        for r in d.rows(
            "SELECT status, count(*) AS n FROM agreement.agreement WHERE property_id = :p "
            "AND type IN ('lot_lease', 'residential_lease', 'commercial_lease', "
            "'seasonal_stay') GROUP BY status",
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
        "SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) AS "
        "name, lower(r.valid) AS since "
        "FROM identity.party_role r JOIN identity.party p ON p.id = r.party_id "
        "WHERE r.entity_id = :p AND r.role = 'team_member' AND r.valid @> now() "
        "ORDER BY lower(r.valid)",
        p=prop["id"],
    )
    documents = d.rows(
        "SELECT d.id, d.title, d.filed_at, rc.category AS kind, "
        + DOCUMENT_FEATURE_SQL.format(d="d.id")
        + " AS feature FROM governance.document d "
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
        "documents": openable(d, documents),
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


def _site_map(d, prop, sites):
    from upp.web.team_sitemap import site_map

    return site_map(d, prop, sites)


@router.get("/community")
def community(request: Request):
    """The asset record (decision 0017): header, tabs, eight figures with their basis, the
    operating statement, the rent roll by site type, the open balance by age, the asset's
    particulars, the home site map and the activity behind the figures."""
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
            owed_share=(100 * owed / c["rent_roll"]) if c["rent_roll"] else None,
            statement=operating_statement(d, prop, c["total"]),
            roll=rent_roll_by_type(c["site_map"]),
            aging=aging(d, owing),
            activity=activity(d, prop),
            status_words=STATUS_WORDS,
            sm=_site_map(d, prop, c["site_map"]),
            review_count=d.value(
                "SELECT count(*) FROM reputation.review WHERE property_id = :p", p=prop["id"]
            ),
            comp_count=d.value(
                "SELECT count(*) FROM market.comp WHERE property_id = :p AND removed_at IS NULL",
                p=prop["id"],
            ),
        )


@router.get("/community/statement.csv")
def statement_csv(request: Request):
    """The operating statement, year to date, filed under the asset's shortcode."""
    import csv
    import io

    with team_door(request) as d:
        prop = _prop_or_404(d)
        c = _community(d, prop)
        st = operating_statement(d, prop, c["total"])
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Section", "Account", f"Actual {st['year']} to date", "Per site", "Of income"])
        for section, rows, total in (
            ("Income", st["income"], st["income_total"]),
            ("Operating expenses", st["expense"], st["expense_total"]),
        ):
            for r in rows:
                w.writerow(
                    [
                        section,
                        r["name"],
                        f"{r['amount']:.2f}",
                        f"{r['per_site']:.2f}",
                        "" if r["share"] is None else f"{r['share']:.1f}",
                    ]
                )
            w.writerow([section, f"Total {section.lower()}", f"{total:.2f}", "", ""])
        w.writerow(["Net operating income", "", f"{st['noi']:.2f}", "", ""])
        name = f"{c['profile']['shortcode']}_OperatingStatement{st['year']}_{st['as_of']}_v01.csv"
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )


def operating_statement(d: Door, prop: dict, sites: int) -> dict:
    """Income and operating expense by account, year to date, from the journal. Budget and
    prior-year columns are added once a budget is loaded and a year has closed here."""
    today = _today_at(prop)
    rows = d.rows(
        "SELECT acc.name, j.account_type::text AS type, sum(j.signed_amount) AS signed "
        "FROM ledger.journal_line j JOIN ledger.account acc ON acc.id = j.account_id "
        "WHERE j.entity_id = :p AND j.transaction_date >= :y "
        "AND j.account_type::text = ANY(:types) AND lower(acc.name) <> ALL(:nx) "
        "GROUP BY acc.name, j.account_type "
        "HAVING sum(j.signed_amount) <> 0 ORDER BY acc.name",
        p=prop["id"],
        nx=list(NOI_EXCLUDED),
        y=date(today.year, 1, 1),
        types=list(INCOME_TYPES + EXPENSE_TYPES),
    )
    income = [
        {"name": r["name"], "amount": -r["signed"]} for r in rows if r["type"] in INCOME_TYPES
    ]
    expense = [
        {"name": r["name"], "amount": r["signed"]} for r in rows if r["type"] in EXPENSE_TYPES
    ]
    income.sort(key=lambda r: -r["amount"])
    expense.sort(key=lambda r: -r["amount"])
    income_total = sum((r["amount"] for r in income), ZERO)
    expense_total = sum((r["amount"] for r in expense), ZERO)
    for r in income + expense:
        r["per_site"] = (r["amount"] / sites) if sites else ZERO
        r["share"] = (100 * r["amount"] / income_total) if income_total else None
    return {
        "year": today.year,
        "as_of": today,
        "income": income,
        "expense": expense,
        "income_total": income_total,
        "expense_total": expense_total,
        "noi": income_total - expense_total,
        "noi_meaningful": bool(expense),
        "margin": (100 * (income_total - expense_total) / income_total)
        if income_total and expense
        else None,
        "per_site": ((income_total - expense_total) / sites) if sites else ZERO,
    }


def rent_roll_by_type(site_map: list[dict]) -> dict:
    """The rent roll summarised by site type: sites, occupied, scheduled monthly charges and
    the average per occupied site. Totals are the sum of the rows."""
    groups: dict[str, dict] = {}
    for s in site_map:
        g = groups.setdefault(
            s["kind"],
            {"kind": s["kind"], "code": s["kind_code"], "sites": 0, "occupied": 0, "monthly": ZERO},
        )
        g["sites"] += 1
        if s["agreement_id"]:
            g["occupied"] += 1
            g["monthly"] += s["monthly"]
    rows = sorted(groups.values(), key=lambda g: -g["sites"])
    for g in rows:
        g["avg"] = (g["monthly"] / g["occupied"]) if g["occupied"] else None
        g["occupancy"] = (100 * g["occupied"] / g["sites"]) if g["sites"] else None
    sites = sum(g["sites"] for g in rows)
    occupied = sum(g["occupied"] for g in rows)
    monthly = sum((g["monthly"] for g in rows), ZERO)
    return {
        "rows": rows,
        "sites": sites,
        "occupied": occupied,
        "vacant": sites - occupied,
        "monthly": monthly,
        "avg": (monthly / occupied) if occupied else None,
        "occupancy": (100 * occupied / sites) if sites else None,
    }


AGE_BUCKETS = [
    ("current", "Not yet due", None, 0),
    ("d30", "1 to 30 days", 1, 30),
    ("d60", "31 to 60 days", 31, 60),
    ("d90", "61 to 90 days", 61, 90),
    ("d90p", "Over 90 days", 91, None),
]


def aging(d: Door, owing: list[dict]) -> dict:
    """What households owe, by days past due. Each household's balance is matched to its
    newest open charges first, so the oldest charge is the one still owed; any part of a
    balance no open charge explains (an opening balance carried in at conversion) is shown
    on its own line, never guessed into a bucket. The buckets sum to the open balance."""
    today = date.today()
    ids = [r["id"] for r in owing]
    charges: dict[uuid.UUID, list] = {}
    if ids:
        for r in d.rows(
            "SELECT agreement_id, due_on, open_amount FROM ledger.open_charge "
            "WHERE agreement_id = ANY(:ids) AND open_amount > 0 ORDER BY due_on DESC",
            ids=ids,
        ):
            charges.setdefault(r["agreement_id"], []).append(r)
    totals = {k: ZERO for k, *_ in AGE_BUCKETS}
    counts = {k: set() for k, *_ in AGE_BUCKETS}
    carried = ZERO
    carried_n = 0
    for r in owing:
        left = r["balance"]
        per = {k: ZERO for k, *_ in AGE_BUCKETS}
        per["carried"] = ZERO
        r["aged"] = per
        for ch in charges.get(r["id"], []):
            if left <= 0:
                break
            take = min(left, ch["open_amount"])
            late = (today - ch["due_on"]).days
            key = next(
                k
                for k, _, lo, hi in AGE_BUCKETS
                if (lo is None and late <= 0)
                or (lo is not None and late >= lo and (hi is None or late <= hi))
            )
            totals[key] += take
            per[key] += take
            counts[key].add(r["id"])
            left -= take
        if left > 0:
            carried += left
            per["carried"] = left
            carried_n += 1
    owed = sum((r["balance"] for r in owing), ZERO)
    rows = [
        {
            "key": k,
            "label": label,
            "amount": totals[k],
            "count": len(counts[k]),
            "share": (100 * totals[k] / owed) if owed else None,
        }
        for k, label, *_ in AGE_BUCKETS
    ]
    if carried:
        rows.append(
            {
                "key": "carried",
                "label": "Carried in at conversion, age not on file",
                "amount": carried,
                "count": carried_n,
                "share": (100 * carried / owed) if owed else None,
            }
        )
    return {"rows": rows, "owed": owed, "count": len(owing)}


ACTIVITY_SQL = """
SELECT occurred_at AS at, action, table_name, record_id, actor, reason
  FROM governance.property_activity(:p, :n)
"""

POSTINGS_SQL = """
SELECT t.transaction_date::date AS on_day, t.narration, count(DISTINCT t.id) AS n,
       sum(j.signed_amount) FILTER (WHERE j.signed_amount > 0) AS amount
  FROM ledger.journal_line j JOIN ledger.transaction t ON t.id = j.transaction_id
 WHERE j.entity_id = :p
 GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC LIMIT 6
"""

ACTIVITY_WORDS = {
    "agreement.agreement": ("Lease", "/team/residents/{}"),
    "service.service_issue": ("Service request", "/team/requests/{}"),
    "governance.document": ("Document", "/team/documents/{}"),
    "inventory.property_profile": ("Community details", "/team/community/edit"),
}
ACTION_WORDS = {
    "insert": "recorded",
    "update": "changed",
    "delete": "removed",
    "export": "exported",
}


def _doc_shut(record_id, shut: set) -> bool:
    return any(str(x) == str(record_id) for x in shut)


def _is_uuid(v: str) -> bool:
    try:
        uuid.UUID(v)
    except ValueError:
        return False
    return True


def _actor_party(actor: str) -> uuid.UUID | None:
    if actor.startswith("party:") and _is_uuid(actor[6:]):
        return uuid.UUID(actor[6:])
    return None


LABELS_SQL = """
SELECT id, reference AS label FROM agreement.agreement WHERE id = ANY(:ids)
UNION ALL SELECT id, summary FROM service.service_issue WHERE id = ANY(:ids)
UNION ALL SELECT id, title FROM governance.document WHERE id = ANY(:ids)
"""


def activity(
    d: Door, prop: dict, limit: int = 24, keep: set | None = None, cap: int | None = 10
) -> list[dict]:
    """Every recorded change to the asset's records, who made it and why, from the audit
    trail, with the journal's postings beside them. Rows the audit trail holds without an
    actor (bulk loads) are summarised by their postings, not listed one by one."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(prop["time_zone"])
    changes = [dict(r) for r in d.rows(ACTIVITY_SQL, p=prop["id"], n=limit)]
    if keep is not None:
        changes = [r for r in changes if r["record_id"] in keep]
    ids = list({r["record_id"] for r in changes if r["record_id"]})
    labels = {r["id"]: r["label"] for r in d.rows(LABELS_SQL, ids=ids)} if ids else {}
    pids = list({p for r in changes if (p := _actor_party(r["actor"]))})
    people = (
        {
            r["id"]: r["name"]
            for r in d.rows(
                "SELECT id, concat_ws(' ', given_name, family_name) AS name "
                "FROM identity.party WHERE id = ANY(:ids)",
                ids=pids,
            )
        }
        if pids
        else {}
    )
    doc_ids = list({r["record_id"] for r in changes if r["table_name"] == "governance.document"})
    shut = (
        {
            r["id"]
            for r in d.rows(
                "SELECT doc.id, " + DOCUMENT_FEATURE_SQL.format(d="doc.id") + " AS feature "
                "FROM governance.document doc WHERE doc.id::text = ANY(:ids)",
                ids=[str(i) for i in doc_ids],
            )
            if not d.can(r["feature"])
        }
        if doc_ids
        else set()
    )
    out = []
    seen = set()
    for r in changes:
        noun, href = ACTIVITY_WORDS[r["table_name"]]
        key = (r["table_name"], r["record_id"], r["action"], r["reason"])
        if key in seen:
            continue
        seen.add(key)
        who = r["actor"]
        if (pid := _actor_party(who)) is not None:
            who = people.get(pid) or "A resident"
        elif who == "demo":
            who = "Demonstration setup"
        at = r["at"].astimezone(tz)
        label = labels.get(r["record_id"])
        out.append(
            {
                "at": at,
                "day": at.date(),
                "what": f"{noun} {ACTION_WORDS[r['action']]}" + (f" · {label}" if label else ""),
                "who": who,
                "why": r["reason"],
                "href": None if _doc_shut(r["record_id"], shut) else href.format(r["record_id"]),
                "kind": "change",
            }
        )
    for r in d.rows(POSTINGS_SQL, p=prop["id"]) if keep is None else []:
        n = r["n"]
        why = f"{n} {'posting' if n == 1 else 'postings'}"
        if r["amount"] is not None:
            why += f" · ${r['amount']:,.2f}"
        out.append(
            {
                "at": None,
                "day": r["on_day"],
                "what": r["narration"],
                "who": None,
                "why": why,
                "href": "/team/community/books",
                "kind": "posting",
            }
        )
    out.sort(
        key=lambda a: (a["day"], a["at"] is not None, a["at"].timestamp() if a["at"] else 0),
        reverse=True,
    )
    return out if cap is None else out[:cap]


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
        try:  # the community's own description is published words (decision 0053)
            fh.guard(d.session.connection(), prop["id"], "community", values["description"],
                     "\n".join(values["amenities"]))  # fmt: skip
        except fh.WordingHeld:
            return go("/team/community/edit?problem=fair_housing")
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
            **_base(d, "books"),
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


HOUSEHOLD_FACTS_SQL = """
SELECT a.id,
       (SELECT coalesce(sum(cs.amount), 0) FROM agreement.charge_schedule cs
         WHERE cs.agreement_id = a.id AND cs.frequency = 'monthly'
         AND cs.code NOT LIKE 'amenity\\_%'
           AND cs.effective @> current_date) AS monthly,
       (SELECT py.amount FROM ledger.payment py WHERE py.agreement_id = a.id
         ORDER BY py.received_on DESC, py.created_at DESC LIMIT 1) AS last_paid,
       (SELECT py.received_on FROM ledger.payment py WHERE py.agreement_id = a.id
         ORDER BY py.received_on DESC, py.created_at DESC LIMIT 1) AS last_paid_on,
       e.shortcode
  FROM agreement.agreement a JOIN entity.entity e ON e.id = a.property_id
 WHERE a.id = ANY(:ids)
"""


def open_balance(d: Door) -> dict:
    """Every household's balance with its age, last payment and monthly charges, the
    totals, and the tie from what households owe to the ledger's receivable."""
    everyone = [dict(r) for r in d.rows(RESIDENTS_SQL, props=d.team_properties)]
    owing = sorted((r for r in everyone if r["balance"] > 0), key=lambda r: -r["balance"])
    credit = [r for r in everyone if r["balance"] < 0]
    aged = aging(d, owing)
    facts = (
        {r["id"]: dict(r) for r in d.rows(HOUSEHOLD_FACTS_SQL, ids=[r["id"] for r in owing])}
        if owing
        else {}
    )
    for r in owing:
        f = facts.get(r["id"], {})
        r["monthly"] = f.get("monthly") or ZERO
        r["months"] = (r["balance"] / r["monthly"]) if r["monthly"] else None
        r["last_paid"] = f.get("last_paid")
        r["last_paid_on"] = f.get("last_paid_on")
        r["shortcode"] = f.get("shortcode")
        r["former"] = not r["site"] or r["status"] == "ended"
    tz = {p["id"]: _today_at(p) for p in properties(d)}
    today = min(tz.values()) if tz else date.today()
    promised = current_promise(promises_for(d.session, [r["id"] for r in owing], today))
    for r in owing:
        r["promise"] = promised.get(r["id"])
        if r["promise"] and r["property_id"] in tz:  # status on the community's own day
            r["promise"]["status"] = status_of(r["promise"], tz[r["property_id"]])
    owed = aged["owed"]
    former = [r for r in owing if r["former"]]
    credits = sum((r["balance"] for r in credit), ZERO)
    receivable = d.value(
        "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
        "WHERE property_id = ANY(:p) AND account_type = 'RECEIVABLE'",
        p=d.team_properties,
    )
    charges = d.value(
        "SELECT coalesce(sum(cs.amount), 0) FROM agreement.charge_schedule cs "
        "JOIN agreement.agreement a ON a.id = cs.agreement_id WHERE a.property_id = ANY(:p) "
        "AND a.status NOT IN ('ended', 'cancelled') AND cs.frequency = 'monthly' "
        "AND cs.code NOT LIKE 'amenity\\_%' "
        "AND cs.effective @> current_date",
        p=d.team_properties,
    )
    households = sum(1 for r in everyone if r["site"] and r["status"] != "ended")
    over30 = sum((r["aged"]["d60"] + r["aged"]["d90"] + r["aged"]["d90p"] for r in owing), ZERO)
    two_months = [r for r in owing if r["months"] is not None and r["months"] >= 2]
    steps = [
        ("Two months or more of charges owed", len(two_months), "/team/balances?show=two_months"),
        ("Former residents with a balance", len(former), "/team/balances?show=former"),
        (
            "Balances carried in at conversion",
            sum(1 for r in owing if r["aged"]["carried"]),
            "/team/balances?show=carried",
        ),
        (
            "Promises due today or open",
            sum(1 for r in owing if r["promise"] and r["promise"]["status"] in ("open", "due")),
            "/team/balances?show=promised",
        ),
        (
            "Promises broken",
            sum(1 for r in owing if r["promise"] and r["promise"]["status"] == "broken"),
            "/team/balances?show=broken",
        ),
        ("Households in credit, to review for refund", len(credit), None),
    ]
    return {
        "everyone": everyone,
        "owing": owing,
        "credit": credit,
        "aged": aged,
        "owed": owed,
        "count": len(owing),
        "households": households,
        "former": former,
        "former_owed": sum((r["balance"] for r in former), ZERO),
        "credits": credits,
        "receivable": receivable,
        "unassigned": receivable - owed - credits,
        "charges": charges,
        "share": (100 * owed / charges) if charges else None,
        "over30": over30,
        "steps": steps,
        "largest": owing[0]["balance"] if owing else ZERO,
    }


SHOW = {
    "all": lambda r: True,
    "current": lambda r: not r["former"],
    "former": lambda r: r["former"],
    "two_months": lambda r: r["months"] is not None and r["months"] >= 2,
    "carried": lambda r: r["aged"]["carried"] > 0,
    "promised": lambda r: bool(r["promise"]) and r["promise"]["status"] in ("open", "due"),
    "broken": lambda r: bool(r["promise"]) and r["promise"]["status"] == "broken",
    "no_promise": lambda r: not r["promise"] or r["promise"]["status"] == "broken",
}


def _filtered(ob: dict, q: str, show: str) -> list[dict]:
    rows = [r for r in ob["owing"] if SHOW.get(show, SHOW["all"])(r)]
    if q.strip():
        needle = q.strip().casefold()
        rows = [
            r
            for r in rows
            if needle in r["names"].casefold()
            or needle in (r["site"] or "").casefold()
            or needle in r["reference"].casefold()
        ]
    return rows


@router.get("/balances")
def balances(request: Request, q: str = "", show: str = "all"):
    """The open balance (decision 0019): every household that owes, by age, with the tie
    from what households owe to the ledger's resident receivable."""
    with team_door(request) as d:
        _prop_or_404(d)
        ob = open_balance(d)
        shown = _filtered(ob, q, show)
        return page(
            request,
            "team/balances.html",
            d,
            **_base(d, "balances"),
            ob=ob,
            owing=shown,
            count=ob["count"],
            owed=ob["owed"],
            q=q,
            show=show if show in SHOW else "all",
            shown_total=sum((r["balance"] for r in shown), ZERO),
            status_words=STATUS_WORDS,
            promise_words=PROMISE_WORDS,
            buckets=[(k, label) for k, label, *_ in AGE_BUCKETS],
        )


@router.get("/balances.csv")
def balances_csv(request: Request, q: str = "", show: str = "all"):
    import csv
    import io

    with team_door(request) as d:
        _prop_or_404(d)
        ob = open_balance(d)
        rows = _filtered(ob, q, show)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(
            [
                "Asset",
                "Household",
                "Lease",
                "Home site",
                "Status",
                "Balance",
                *[label for _, label, *_ in AGE_BUCKETS],
                "Carried in at conversion",
                "Monthly charges",
                "Months owed",
                "Last payment",
                "Last payment on",
                "Promise",
                "Promise amount",
                "Promised by",
                "Received toward promise",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r["shortcode"],
                    r["names"],
                    r["reference"],
                    r["site"] or "",
                    "Former" if r["former"] else "Current",
                    f"{r['balance']:.2f}",
                    *[f"{r['aged'][k]:.2f}" for k, *_ in AGE_BUCKETS],
                    f"{r['aged']['carried']:.2f}",
                    f"{r['monthly']:.2f}",
                    "" if r["months"] is None else f"{r['months']:.1f}",
                    "" if r["last_paid"] is None else f"{r['last_paid']:.2f}",
                    r["last_paid_on"] or "",
                    PROMISE_WORDS[r["promise"]["status"]] if r["promise"] else "",
                    f"{r['promise']['amount']:.2f}" if r["promise"] else "",
                    r["promise"]["promised_on"] if r["promise"] else "",
                    f"{r['promise']['paid_toward']:.2f}" if r["promise"] else "",
                ]
            )
        # The asset screens always show one asset (decision 0016 scope).
        prefix = d.value(
            "SELECT shortcode FROM entity.entity WHERE id = :p", p=d.team_properties[0]
        )
        name = f"{prefix}_OpenBalance_{date.today()}_v01.csv"
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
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
SELECT s.id, s.code, s.name, __SITE_KIND__ AS kind, c.code AS kind_code, c.id AS kind_id,
       s.space_type::text AS space_type, s.occupancy_modes::text[] AS modes,
       (SELECT pa.code FROM inventory.space pa WHERE pa.id = s.parent_id) AS parent_code,
       oc.agreement_id, oc.lower_at,
       a.status, a.reference,
       coalesce((SELECT string_agg(coalesce(p.organization_name, concat_ws(' ', p.given_name,
           p.family_name)), ' & '
                                   ORDER BY ap.id)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = a.id AND ap.role = 'lessee'), '') AS names,
       coalesce((SELECT sum(cs.amount) FROM agreement.charge_schedule cs
                  WHERE cs.agreement_id = a.id AND cs.frequency = 'monthly'
                  AND cs.code NOT LIKE 'amenity\\_%'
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
 WHERE s.property_id = ANY(:props) AND inventory.is_rentable(s.space_type)
   AND s.space_type NOT IN ('amenity', 'event_space') AND s.retired_at IS NULL
""".replace("__SITE_KIND__", SITE_KIND)


def _site_key(code: str) -> tuple:
    """Natural order for site codes: 2 before 10, letters after numbers."""
    digits = "".join(ch for ch in code if ch.isdigit())
    return (int(digits) if digits else 10**9, code)


@router.get("/sites")
def site_list(request: Request, q: str = "", show: str = "all", kind: str = ""):
    with team_door(request) as d:
        props = properties(d)
        rows = [dict(r) for r in d.rows(SITES_SQL, props=d.team_properties)]
        kinds = sorted({(r["kind_code"], r["kind"]) for r in rows}, key=lambda k: k[1])
        type_links = sorted({(r["kind_id"], r["kind"]) for r in rows}, key=lambda k: k[1])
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
                r
                for r in rows
                if needle in r["code"].casefold()
                or needle in r["names"].casefold()
                or needle in (r["name"] or "").casefold()
            ]
        rows.sort(key=lambda r: _site_key(r["code"]))
        from upp.web import views

        rows, vb = views.bar(request, d, views.SITES, rows)
        from upp.web.details import labels_for

        site_labels = labels_for(d, "space", [r["id"] for r in rows])
        household_labels = labels_for(
            d, "agreement", [r["agreement_id"] for r in rows if r["agreement_id"]]
        )
        for r in rows:
            r["labels"] = site_labels.get(r["id"], [])
            r["household_labels"] = household_labels.get(r["agreement_id"], [])
        return page(
            request,
            "team/sites.html",
            d,
            **_base(d, "sites"),
            rows=rows,
            vb=vb,
            q=q,
            show=show,
            kind=kind,
            kinds=kinds,
            type_links=type_links,
            total=total,
            occupied=occupied,
            status_words=STATUS_WORDS,
            units_word=units_word(props[0]["asset_class"] if props else None),
            space_words=SPACE_WORDS,
            structures=[
                {**dict(r), "words": SPACE_WORDS[r["space_type"]]}
                for r in d.rows(
                    "SELECT id, code, space_type::text AS space_type FROM inventory.space "
                    "WHERE property_id = ANY(:p) AND NOT inventory.is_rentable(space_type) "
                    "AND retired_at IS NULL ORDER BY space_type, code",
                    p=d.team_properties,
                )
            ],
        )


def equipment_at(d, props, today, *, space_id):
    from upp.web.team_assets import equipment

    return equipment(d, props, today, space_id=space_id)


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
                "SELECT h.*, hp.valid, coalesce(coalesce(p.organization_name, concat_ws(' ', "
                "p.given_name, p.family_name)), "
                "e.display_name, e.legal_name) AS owner FROM inventory.home h "
                "JOIN inventory.home_placement hp ON hp.home_id = h.id AND hp.lot_id = :s "
                "AND hp.valid @> current_date "
                "LEFT JOIN identity.party p ON p.id = h.owner_party_id "
                "LEFT JOIN entity.entity e ON e.id = h.owner_entity_id WHERE h.id = :h",
                s=space_id,
                h=s["home_id"],
            )
        from upp.web import details

        site = d.row(
            "SELECT square_feet, bedrooms, bathrooms, lot_length_ft, lot_width_ft "
            "FROM inventory.space WHERE id = :s",
            s=space_id,
        )
        home_more = None
        if home:
            home_more = {
                "rooms": details.home_rooms(d, home["id"]),
                "finishes": details.home_finishes(d, home["id"]),
                "status": details.statuses(d, "home_status", "home_id", home["id"]),
                "fields": details.custom_fields(d, "home", home["id"]),
            }
        history = d.rows(
            "SELECT oc.agreement_id, lower(oc.during) AS from_at, upper(oc.during) AS to_at, "
            "oc.released_at, oc.reason::text AS reason, a.reference, a.status, "
            "coalesce((SELECT string_agg(coalesce(p.organization_name, concat_ws(' ', "
            "p.given_name, p.family_name)), ' & ') "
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
                    "AND inventory.is_rentable(space_type) AND space_type NOT IN ('amenity', "
                    "'event_space') "
                    "AND retired_at IS NULL",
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
            home_more=home_more,
            site=site,
            site_status=details.statuses(d, "space_status", "space_id", space_id),
            site_fields=details.custom_fields(d, "space", space_id),
            labels=details.labels_for(d, "space", [space_id]).get(space_id, []),
            household_labels=details.labels_for(
                d, "agreement", [s["agreement_id"]] if s["agreement_id"] else []
            ).get(s["agreement_id"], []),
            history=history,
            requests=requests,
            equipment=equipment_at(d, d.team_properties, _today_at(prop), space_id=space_id),
            space_words=SPACE_WORDS,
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
        "(SELECT p.reference FROM ledger.payment p WHERE p.transaction_id = t.id) AS ref, "
        "t.transaction_no, coalesce("
        " (SELECT p.created_by FROM ledger.payment p WHERE p.transaction_id = t.id), "
        " (SELECT c.created_by FROM ledger.charge c WHERE c.transaction_id = t.id LIMIT 1)) "
        " AS posted_by "
        "FROM ledger.journal_line j JOIN ledger.transaction t ON t.id = j.transaction_id "
        "WHERE j.agreement_id = :a AND j.account_type = 'RECEIVABLE' "
        "GROUP BY t.id, t.transaction_date, t.narration, t.transaction_no "
        "ORDER BY t.transaction_date, t.id",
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


@router.get("/residents/{agreement_id}/activity")
def household_timeline(request: Request, agreement_id: uuid.UUID, show: str = "all"):
    """One timeline of everything that has happened with the household (decision 0030)."""
    from upp.web.timeline import KINDS, counts, timeline

    show = show if show in dict(KINDS) else "all"
    with team_door(request) as d:
        a = _agreement_or_404(d, agreement_id)
        prop = next(p for p in properties(d) if p["id"] == a["property_id"])
        entries = timeline(d, prop, agreement_id, _today_at(prop))
        return page(
            request,
            "team/activity.html",
            d,
            **_base(d, "residents"),
            a=a,
            entries=[e for e in entries if show == "all" or e["kind"] == show],
            counts=counts(entries),
            kinds=KINDS,
            show=show,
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
            "SELECT p.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name, "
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
        documents = openable(d, documents_for(d, agreement_id))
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
        "doc.shortcode, " + DOCUMENT_FEATURE_SQL.format(d="doc.id") + " AS feature "
        "FROM governance.document doc "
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
            "c.content, " + DOCUMENT_FEATURE_SQL.format(d="doc.id") + " AS feature "
            "FROM governance.document doc JOIN governance.document_content c "
            "ON c.document_id = doc.id WHERE doc.id = :i",
            i=document_id,
        )
        if doc is None:
            raise HTTPException(404, "No such document on your account.")
        if not d.can(doc["feature"]):
            raise HTTPException(403, "Your role does not open this kind of document.")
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
            "SELECT p.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name, "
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


def household_activity(
    d: Door, prop: dict, agreement_id: uuid.UUID, limit: int | None = 8
) -> list[dict]:
    """The asset's activity trail narrowed to one household: changes to its lease, its
    service requests and its documents."""
    mine = {agreement_id}
    mine |= {
        r["id"]
        for r in d.rows(
            "SELECT id FROM service.service_issue WHERE agreement_id = :a", a=agreement_id
        )
    }
    mine |= {r.id for r in documents_for(d, agreement_id)}
    changes = [
        a for a in activity(d, prop, limit=400, keep=mine, cap=None) if a["kind"] == "change"
    ]
    return changes if limit is None else changes[:limit]
