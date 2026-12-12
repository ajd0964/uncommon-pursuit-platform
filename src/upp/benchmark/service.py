"""Industry and cohort benchmarks (decision 0048): where benchmark figures come from, how
each property's own figures are measured on the same terms, the variance between them,
and the improvements suggested where a property trails, ranked by what the gap is worth.

Two kinds of benchmark are read:
- industry: dated readings loaded from a named source (benchmark.reading), matched to the
  property by asset class, region and size, the most specific match winning;
- peer cohort: the median of the other properties of the same class in view, computed
  live from their own records (confidence Derived), shown from MIN_PEERS peers.

Nothing is estimated. A metric the property cannot yet measure says what it is waiting
for; a gap is priced only where the dollar arithmetic rests on the property's own figures;
every figure carries its source, its period and its confidence. Suggestions are advisory
and a person decides; each decision is recorded and never changed.

Functions take a SQLAlchemy connection already in the caller's role, so reads and writes
run under row-level security like every other screen.
"""

from __future__ import annotations

import csv
import io
import statistics
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from upp.benchmark import metrics as M
from upp.market import service as market

ZERO = Decimal(0)
STALE_DAYS = 730  # a reading whose period ended more than two years ago is not compared
MIN_PEERS = 3
# Net operating income takes operating revenue and operating expense only; non-operating
# income and other expense fall below it, into net income (decision 0081).
INCOME_TYPES = ("OPERATING_REVENUE",)
EXPENSE_TYPES = ("OPERATING_EXPENSE", "DIRECT_EXPENSE", "OVERHEAD_EXPENSE")
CSV_COLUMNS = ("source", "metric", "asset_class", "region", "size_band", "statistic", "value",
               "period_start", "period_end", "published_on", "confidence", "citation")  # fmt: skip
LONGEST_IMPORT = 5000
DECISIONS = (("accept", "Accept"), ("defer", "Defer"), ("decline", "Decline"))
DECISION_WORDS = {"accept": "Accepted", "defer": "Deferred", "decline": "Declined"}
TYPICAL = ("median", "mean")


class BenchmarkRefused(ValueError):
    """A source, reading or decision the platform will not record, in plain words."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


# Sources -----------------------------------------------------------------------------------


def add_source(
    conn,
    *,
    key: str,
    name: str,
    publisher: str,
    kind: str,
    url: str | None = None,
    license_terms: str | None = None,
    cost_note: str | None = None,
    license_held: bool = False,
) -> uuid.UUID:
    key = (key or "").strip().lower()
    if kind not in ("public", "licensed", "manual"):
        raise BenchmarkRefused("A source is public, licensed or manual.")
    if not (name or "").strip() or not (publisher or "").strip():
        raise BenchmarkRefused("A source needs its name and publisher.")
    if url and not url.startswith("https://"):
        raise BenchmarkRefused("A source's link must start with https://.")
    if _q(conn, "SELECT 1 FROM benchmark.source WHERE key = :k", k=key).one_or_none():
        raise BenchmarkRefused(f"A source with the key {key} is already on file.")
    return _q(
        conn,
        "INSERT INTO benchmark.source (key, name, publisher, kind, url, license_terms, "
        "cost_note, license_held) VALUES (:k, :n, :p, :kind, :u, :lt, :c, :h) RETURNING id",
        k=key,
        n=name.strip(),
        p=publisher.strip(),
        kind=kind,
        u=url or None,
        lt=license_terms,
        c=cost_note,
        h=bool(license_held),
    ).scalar_one()


def set_license(conn, source_id: uuid.UUID, held: bool) -> None:
    done = _q(
        conn,
        "UPDATE benchmark.source SET license_held = :h WHERE id = :s AND kind = 'licensed' "
        "RETURNING id",
        h=held,
        s=source_id,
    ).one_or_none()
    if done is None:
        raise BenchmarkRefused("Only a licensed source has a licence to mark.")


def sources(conn) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT s.*, (SELECT count(*) FROM benchmark.reading r WHERE r.source_id = s.id) "
            "AS readings, (SELECT max(r.published_on) FROM benchmark.reading r "
            "WHERE r.source_id = s.id) AS latest FROM benchmark.source s "
            "WHERE s.retired_at IS NULL ORDER BY s.kind DESC, s.name",
        ).mappings()
    ]


# Readings ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    source: str
    metric: str
    asset_class: str
    region: str
    size_band: str
    statistic: str
    value: Decimal
    period_start: date
    period_end: date
    published_on: date
    confidence: str
    citation: str
    note: str | None = None


def _check(r: Reading, today: date) -> None:
    metric = M.BY_KEY.get(r.metric)
    if metric is None:
        raise BenchmarkRefused(f"{r.metric} is not a metric the platform benchmarks.")
    if r.asset_class not in (*M.ALL_CLASSES, "all"):
        raise BenchmarkRefused(f"{r.asset_class} is not an asset class.")
    if r.asset_class != "all" and r.asset_class not in metric.classes:
        raise BenchmarkRefused(f"{metric.label} is not measured for {r.asset_class}.")
    if not (r.region == "US" or (len(r.region) == 2 and r.region.isalpha() and r.region.isupper())):
        raise BenchmarkRefused("Region is US or a two-letter state code.")
    if r.size_band not in M.SIZE_WORDS:
        raise BenchmarkRefused(f"Size band is one of {', '.join(M.SIZE_WORDS)}.")
    if r.statistic not in M.STATISTIC_WORDS:
        raise BenchmarkRefused(f"Statistic is one of {', '.join(M.STATISTIC_WORDS)}.")
    if r.confidence not in ("confirmed", "reported", "synthetic"):
        raise BenchmarkRefused("Confidence is confirmed, reported or synthetic.")
    if not (r.citation or "").strip():
        raise BenchmarkRefused("Every figure needs its citation: the report, table or page.")
    if r.period_end < r.period_start:
        raise BenchmarkRefused("The period ends before it starts.")
    if r.published_on > today:
        raise BenchmarkRefused("A figure cannot be published in the future.")
    if r.period_start > r.published_on:
        raise BenchmarkRefused("The period starts after the figure was published.")
    if metric.unit == "pct" and not (ZERO <= r.value <= Decimal(100)):
        raise BenchmarkRefused(f"{metric.label} is a percentage from 0 to 100.")
    if metric.unit == "rating" and not (ZERO <= r.value <= Decimal(5)):
        raise BenchmarkRefused(f"{metric.label} is a rating from 0 to 5.")
    if metric.unit in ("usd_month", "usd_year", "hours") and r.value < ZERO:
        raise BenchmarkRefused(f"{metric.label} cannot be negative.")


def _source_id(conn, key: str) -> uuid.UUID:
    s = _q(
        conn,
        "SELECT id, name, kind, license_held, retired_at FROM benchmark.source WHERE key = :k",
        k=key,
    ).one_or_none()
    if s is None or s.retired_at is not None:
        raise BenchmarkRefused(f"No source with the key {key} is on file.")
    if s.kind == "licensed" and not s.license_held:
        raise BenchmarkRefused(f"The licence for {s.name} is not held; its figures cannot load.")
    return s.id


def record(conn, r: Reading, *, today: date) -> uuid.UUID:
    _check(r, today)
    return _q(
        conn,
        "INSERT INTO benchmark.reading (source_id, metric, asset_class, region, size_band, "
        "statistic, value, period_start, period_end, published_on, confidence, citation, "
        "note) VALUES (:s, :m, :a, :r, :z, :st, :v, :ps, :pe, :pub, :c, :cit, :n) RETURNING id",
        s=_source_id(conn, r.source),
        m=r.metric,
        a=r.asset_class,
        r=r.region,
        z=r.size_band,
        st=r.statistic,
        v=r.value,
        ps=r.period_start,
        pe=r.period_end,
        pub=r.published_on,
        c=r.confidence,
        cit=r.citation.strip()[:300],
        n=(r.note or "").strip()[:300] or None,
    ).scalar_one()


def _day(raw: str | None, what: str) -> date:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        raise BenchmarkRefused(f"{what} must be written YYYY-MM-DD.") from None


def parse(raw: str, today: date) -> list[Reading]:
    """Rows under the CSV_COLUMNS header (plus an optional note). All or nothing: one bad
    row refuses the file and names the row."""
    rows = list(csv.DictReader(io.StringIO(raw.strip())))
    if not rows:
        raise BenchmarkRefused("The file has no rows under its header.")
    missing = [c for c in CSV_COLUMNS if c not in rows[0]]
    if missing:
        raise BenchmarkRefused(f"The header is missing {', '.join(missing)}.")
    if len(rows) > LONGEST_IMPORT:
        raise BenchmarkRefused(f"A file can hold at most {LONGEST_IMPORT:,} figures.")
    out = []
    for n, row in enumerate(rows, start=2):
        try:
            raw_value = (row.get("value") or "").replace("$", "").replace(",", "")
            raw_value = raw_value.replace("%", "").strip()
            try:
                value = Decimal(raw_value)
            except InvalidOperation:
                raise BenchmarkRefused(f"Value {raw_value!r} is not a number.") from None
            r = Reading(
                source=(row.get("source") or "").strip().lower(),
                metric=(row.get("metric") or "").strip().lower(),
                asset_class=(row.get("asset_class") or "").strip().lower(),
                region=(row.get("region") or "US").strip().upper() or "US",
                size_band=(row.get("size_band") or "any").strip().lower() or "any",
                statistic=(row.get("statistic") or "").strip().lower(),
                value=value,
                period_start=_day(row.get("period_start"), "period_start"),
                period_end=_day(row.get("period_end"), "period_end"),
                published_on=_day(row.get("published_on"), "published_on"),
                confidence=(row.get("confidence") or "").strip().lower(),
                citation=(row.get("citation") or "").strip(),
                note=(row.get("note") or "").strip() or None,
            )
            _check(r, today)
        except BenchmarkRefused as why:
            raise BenchmarkRefused(f"Row {n}: {why}") from None
        out.append(r)
    return out


def import_readings(conn, raw: str, *, today: date) -> int:
    readings = parse(raw, today)
    for r in readings:
        try:
            record(conn, r, today=today)
        except BenchmarkRefused as why:
            raise BenchmarkRefused(f"{r.metric} from {r.source}: {why}") from None
    return len(readings)


def recent(conn, limit: int = 40) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT r.*, s.name AS source_name, s.key AS source_key FROM benchmark.reading r "
            "JOIN benchmark.source s ON s.id = r.source_id "
            "ORDER BY r.entered_at DESC LIMIT :n",
            n=limit,
        ).mappings()
    ]


# The property's own figures -----------------------------------------------------------------


def _profile(conn, property_id: uuid.UUID) -> dict:
    return _profiles(conn, [property_id])[property_id]


def _profiles(conn, property_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    return {
        r["id"]: dict(r)
        for r in _q(
            conn,
            "SELECT e.id, e.shortcode, coalesce(e.display_name, e.legal_name) AS name, "
            "pp.primary_asset_class::text AS asset_class, pp.region "
            "FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id "
            "WHERE e.id = ANY(:p)",
            p=list(property_ids),
        ).mappings()
    }


def _gather(conn, property_ids: list[uuid.UUID], *, today: date, unit_types: list[str],
            owed: dict | None = None) -> dict[uuid.UUID, dict]:  # fmt: skip
    """The raw figures `actuals` measures from, for every property named, one grouped query
    per figure rather than one per property (decision 0070). `owed` is property to what its
    households owe where the caller has already read it (the portfolio page has)."""
    from upp.reputation import service as reputation

    ids = list(property_ids)
    year_ago = today - timedelta(days=365)
    raw = {
        pid: {
            "subj": None,
            "lines": [],
            "ended": 0,
            "since": None,
            "owed": ZERO,
            "monthly": ZERO,
            "hours": [],
        }  # fmt: skip
        for pid in ids
    }
    # Monthly charges and average base rent come from one pass over the schedules; the
    # rent is the market comparison's own (market.subject: base rent, no fees).
    rents = {}
    for r in _q(
        conn,
        "SELECT a.property_id, sum(cs.amount) AS monthly, avg(cs.amount) FILTER (WHERE "
        "cs.code IN ('lot_rent', 'rent') AND cs.code NOT LIKE 'amenity\\_%') AS rent "
        "FROM agreement.charge_schedule cs "
        "JOIN agreement.agreement a ON a.id = cs.agreement_id WHERE a.property_id = ANY(:p) "
        "AND a.status NOT IN ('ended', 'cancelled') AND cs.frequency = 'monthly' "
        "AND cs.effective @> current_date GROUP BY a.property_id",
        p=ids,
    ):
        raw[r.property_id]["monthly"] = r.monthly
        if r.rent is not None:
            rents[r.property_id] = r.rent
    for pid, subj in market.subjects(conn, ids, unit_types, rents=rents).items():
        raw[pid]["subj"] = subj
    for r in _q(
        conn,
        # From the daily totals the database keeps by account (ledger.account_day).
        "SELECT b.entity_id, acc.name, acc.account_type::text AS type, sum(m.amount) AS signed "
        "FROM ledger.account_day m "
        "JOIN ledger.entity_book b ON b.ledger_entity_id = m.ledger_entity_id "
        "JOIN ledger.account acc ON acc.id = m.account_id "
        "WHERE b.entity_id = ANY(:p) AND m.day > :a AND m.day <= :b "
        "AND acc.account_type::text = ANY(:types) AND lower(acc.name) <> ALL(:nx) "
        "GROUP BY 1, 2, 3",
        p=ids,
        a=year_ago,
        b=today,
        types=list(INCOME_TYPES + EXPENSE_TYPES),
        nx=["depreciation expense", "impairment loss"],
    ):
        raw[r.entity_id]["lines"].append(r)
    for r in _q(
        conn,
        "SELECT property_id, count(*) FILTER (WHERE type IN ('lot_lease', 'residential_lease') "
        "AND status = 'ended' AND ended_on > :a AND ended_on <= :b) AS ended, "
        "min(activated_at) AS since FROM agreement.agreement WHERE property_id = ANY(:p) "
        "GROUP BY property_id",
        p=ids,
        a=year_ago,
        b=today,
    ):
        raw[r.property_id]["ended"], raw[r.property_id]["since"] = r.ended, r.since
    if owed is None:
        owed = {
            r.property_id: r.owed
            for r in _q(
                conn,
                "SELECT property_id, sum(balance) AS owed FROM ledger.agreement_receivable "
                "WHERE property_id = ANY(:p) AND balance > 0 GROUP BY property_id",
                p=ids,
            )
        }
    for pid in ids:
        raw[pid]["owed"] = owed.get(pid) or ZERO
    for r in _q(
        conn,
        "SELECT property_id, reported_at, responded_at FROM service.service_issue "
        "WHERE property_id = ANY(:p) AND responded_at IS NOT NULL AND reported_at > :a",
        p=ids,
        a=datetime.combine(year_ago, datetime.min.time()),
    ):
        raw[r.property_id]["hours"].append(
            Decimal((r.responded_at - r.reported_at).total_seconds()) / 3600
        )
    for pid, online in reputation.online_many(conn, ids, today).items():
        raw[pid]["online"] = online
    return raw


def actuals(conn, property_id: uuid.UUID, *, today: date, unit_types: list[str],
            raw: dict | None = None) -> dict:  # fmt: skip
    """Each metric's figure for the property, measured as its definition says, or None with
    the reason it cannot yet be measured. Also returns the base figures that price a gap.
    `raw` is the property's entry from `_gather` where the caller has gathered it."""
    if raw is None:
        raw = _gather(conn, [property_id], today=today, unit_types=unit_types)[property_id]
    subj = raw["subj"]
    units, occupied = subj["units"] or 0, subj["occupied"] or 0
    out: dict[str, dict] = {}

    def put(key, value, basis, waiting=None):
        out[key] = {"value": value, "basis": basis, "waiting": waiting if value is None else None}

    put("occupancy", subj["occupancy"], f"{occupied} of {units} occupied today",
        "No units on record")  # fmt: skip
    put("avg_rent", subj["rent"], "Base rent on current leases, without fees",
        "No current leases with base rent")  # fmt: skip

    year_ago = today - timedelta(days=365)
    lines = raw["lines"]
    revenue = sum((-r.signed for r in lines if r.type in INCOME_TYPES), ZERO)
    by_line: dict[str, Decimal] = {}
    for r in lines:
        if r.type in EXPENSE_TYPES:
            k = M.opex_line(r.name)
            by_line[k] = by_line.get(k, ZERO) + r.signed
    opex = sum(by_line.values(), ZERO)
    t12 = f"{year_ago + timedelta(days=1):%b %-d, %Y} to {today:%b %-d, %Y}, accrual"
    no_opex = "No operating expense posted in the last twelve months"
    if revenue and opex:
        put("noi_margin", (revenue - opex) / revenue * 100, t12)
    else:
        put("noi_margin", None, t12, no_opex if revenue else "No revenue posted")
    if opex and units:
        put("opex_per_unit", opex / units, f"{t12}, over {units} units")
        for key in M.OPEX_LINE_WORDS:
            put(f"opex_{key}", by_line.get(key, ZERO) / units, f"{t12}, over {units} units")
    else:
        put("opex_per_unit", None, t12, no_opex)
        for key in M.OPEX_LINE_WORDS:
            put(f"opex_{key}", None, t12, no_opex)

    ended, since = raw["ended"], raw["since"]
    if units and since is not None and since.date() <= year_ago:
        put("turnover", Decimal(ended) / Decimal(units) * 100, f"{ended} leases ended in 12 months")
    else:
        put("turnover", None, "Leases ended in 12 months", "Needs twelve months of lease history")

    owed, monthly = raw["owed"] or ZERO, raw["monthly"] or ZERO
    if monthly:
        put("delinquency", owed / monthly * 100, f"${owed:,.0f} owed against ${monthly:,.0f} "
            "monthly charges")  # fmt: skip
    else:
        put("delinquency", None, "Owed against monthly charges", "No scheduled charges")

    hours = raw["hours"]
    if len(hours) >= 10:
        put("response_hours", Decimal(statistics.median(hours)),
            f"Median of {len(hours)} requests answered in 12 months")  # fmt: skip
    else:
        put("response_hours", None, "Requests answered in 12 months",
            f"{len(hours)} answered; shown from 10")  # fmt: skip

    online, online_count, online_sites = raw["online"]
    if online is not None:
        put("review_rating", Decimal(online),
            f"{online_count:,} reviews on {online_sites} sites, 90 days")  # fmt: skip
    else:
        put("review_rating", None, "Online rating", "No online ratings observed in 90 days")

    for key in ("adr", "revpar"):
        put(key, None, "Rooms", "Hospitality operations are not on the platform yet")

    return {
        "metrics": out,
        "units": units,
        "occupied": occupied,
        "rent": subj["rent"],
        "revenue": revenue,
        "monthly_charges": monthly,
    }


# Benchmarks matched to a property -------------------------------------------------------------


def _readings_for(conn, asset_class: str, region: str) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT r.*, s.name AS source_name, s.publisher, s.kind, s.url "
            "FROM benchmark.reading r JOIN benchmark.source s ON s.id = r.source_id "
            "WHERE s.retired_at IS NULL AND r.asset_class IN (:a, 'all') "
            "AND r.region IN (:r, 'US') ORDER BY r.period_end DESC, r.entered_at DESC",
            a=asset_class,
            r=region,
        ).mappings()
    ]


def best_match(rows: list[dict], *, metric: str, asset_class: str, region: str, band: str,
               statistics_: tuple[str, ...], today: date) -> dict | None:  # fmt: skip
    """The most specific fresh reading for the metric: asset class, then region, then size
    band; among equals the latest period, then the latest entered."""
    cutoff = today - timedelta(days=STALE_DAYS)
    best, best_score = None, -1
    for r in rows:
        if r["metric"] != metric or r["statistic"] not in statistics_:
            continue
        if r["size_band"] not in (band, "any") or r["period_end"] < cutoff:
            continue
        score = (
            (4 if r["asset_class"] == asset_class else 0)
            + (2 if r["region"] == region else 0)
            + (1 if r["size_band"] == band and band != "any" else 0)
        )
        if score > best_score:  # rows arrive latest first, so ties keep the latest
            best, best_score = r, score
    return best


# Variance and suggestions --------------------------------------------------------------------


def _gap(metric: M.Metric, ours: Decimal, theirs: Decimal) -> dict:
    gap = ours - theirs
    favorable = gap >= 0 if metric.better == "higher" else gap <= 0
    pct = (gap / theirs * 100) if theirs else None
    return {"gap": gap, "gap_pct": pct, "favorable": favorable}


def dollar_impact(metric: M.Metric, ours: Decimal, theirs: Decimal, base: dict) -> dict | None:
    """What closing an unfavorable gap is worth, from the property's own figures: annual
    for income and expense, one-time cash for delinquency. None where no dollar arithmetic
    rests on the property's own figures (turnover, response time, ratings)."""
    units, occupied, rent = base["units"], base["occupied"], base["rent"]
    k = metric.key
    if k == "occupancy" and rent and units:
        return {"amount": (theirs - ours) / 100 * units * rent * 12, "kind": "annual",
                "how": "Open units at the benchmark occupancy × average rent × 12"}  # fmt: skip
    if k == "avg_rent" and occupied:
        return {"amount": (theirs - ours) * occupied * 12, "kind": "annual",
                "how": "Rent gap × occupied units × 12"}  # fmt: skip
    if k == "noi_margin" and base["revenue"]:
        return {"amount": (theirs - ours) / 100 * base["revenue"], "kind": "annual",
                "how": "Margin gap × trailing twelve-month revenue"}  # fmt: skip
    if k.startswith("opex") and units:
        return {"amount": (ours - theirs) * units, "kind": "annual",
                "how": "Expense gap per unit × units"}  # fmt: skip
    if k == "delinquency" and base["monthly_charges"]:
        return {
            "amount": (ours - theirs) / 100 * base["monthly_charges"],
            "kind": "cash",
            "how": "Owed share above benchmark × one month's charges, collected once",
        }
    return None


def canon_on_file(conn) -> dict[tuple[str, str], dict]:
    """The canon sections the platform holds as standards, so an action cites only what the
    record carries: (document, section prefix) to its version and full section name."""
    out = {}
    for r in _q(
        conn,
        "SELECT DISTINCT canon_document, canon_version, canon_section FROM governance.standard "
        "WHERE effective @> current_date",
    ):
        prefix = r.canon_section.split(" ")[0]
        out.setdefault((r.canon_document, prefix), {
            "document": r.canon_document, "version": r.canon_version,
            "section": r.canon_section})  # fmt: skip
    return out


def _decisions(conn, property_id: uuid.UUID) -> dict[str, dict]:
    return _decisions_many(conn, [property_id]).get(property_id, {})


def _decisions_many(conn, property_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, dict]]:
    out: dict[uuid.UUID, dict[str, dict]] = {}
    for r in _q(
        conn,
        "SELECT DISTINCT ON (property_id, action_key) property_id, action_key, decision, note, "
        "decided_at, decided_by FROM benchmark.decision WHERE property_id = ANY(:p) "
        "ORDER BY property_id, action_key, decided_at DESC",
        p=list(property_ids),
    ).mappings():
        row = dict(r)
        out.setdefault(row.pop("property_id"), {})[row["action_key"]] = row
    return out


def variance(conn, property_id: uuid.UUID, *, today: date, unit_types: list[str],
             peers: dict[str, list[Decimal]] | None = None,
             base: dict | None = None, ctx: dict | None = None) -> dict:  # fmt: skip
    """The property against its benchmarks, metric by metric: our figure, the industry
    benchmark (typical and top quartile), the peer cohort median, the local market from the
    property's comps (decision 0035, occupancy and rent only), each gap, and what the
    largest unfavorable gap is worth. `peers` is metric -> the peer properties' figures;
    `base` is the property's actuals where the caller has already measured them; `ctx` holds
    what a portfolio caller gathered once for every property (profile, readings, canon,
    decisions, comps)."""
    if ctx is None:
        prof = _profile(conn, property_id)
        rows = _readings_for(conn, prof["asset_class"], prof["region"])
        ctx = {"profile": prof, "readings": rows, "canon": canon_on_file(conn),
               "decided": _decisions(conn, property_id),
               "comps": market.comps(conn, property_id, today)}  # fmt: skip
    prof, rows, canon, decided = ctx["profile"], ctx["readings"], ctx["canon"], ctx["decided"]
    if base is None:
        base = actuals(conn, property_id, today=today, unit_types=unit_types)
    units = base["units"]  # the same count of unit-type spaces not retired
    band = M.size_band(units)
    comps = market.market_of(ctx["comps"])
    local = {"occupancy": (comps["occupancy"], comps["occupancy_n"]),
             "avg_rent": (comps["rent"], comps["rent_n"])}  # fmt: skip
    lines, suggestions = [], []
    for metric in M.METRICS:
        if prof["asset_class"] not in metric.classes:
            continue
        ours = base["metrics"][metric.key]
        ask = {"metric": metric.key, "asset_class": prof["asset_class"],
               "region": prof["region"], "band": band, "today": today}  # fmt: skip
        typical = best_match(rows, statistics_=TYPICAL, **ask)
        top = best_match(rows, statistics_=("top_quartile",), **ask)
        peer_values = (peers or {}).get(metric.key) or []
        peer = Decimal(statistics.median(peer_values)) if len(peer_values) >= MIN_PEERS else None
        mkt, mkt_n = local.get(metric.key, (None, 0))
        line = {
            "metric": metric,
            "ours": ours["value"],
            "basis": ours["basis"],
            "waiting": ours["waiting"],
            "industry": typical,
            "top": top,
            "peer": peer,
            "peer_n": len(peer_values),
            "market": mkt,
            "market_n": mkt_n,
            "vs_market": None,
            "vs_industry": None,
            "vs_top": None,
            "vs_peer": None,
            "impact": None,
        }
        if ours["value"] is not None:
            if typical:
                line["vs_industry"] = _gap(metric, ours["value"], typical["value"])
            if top:
                line["vs_top"] = _gap(metric, ours["value"], top["value"])
            if peer is not None:
                line["vs_peer"] = _gap(metric, ours["value"], peer)
            if mkt is not None:
                line["vs_market"] = _gap(metric, ours["value"], Decimal(mkt))
            # The impact is priced on the largest unfavorable gap of industry, peers and market.
            candidates = []
            if line["vs_industry"] and not line["vs_industry"]["favorable"]:
                candidates.append(("industry", typical["value"], typical))
            if line["vs_peer"] and not line["vs_peer"]["favorable"]:
                candidates.append(("peer", peer, None))
            if line["vs_market"] and not line["vs_market"]["favorable"]:
                candidates.append(("market", Decimal(mkt), None))
            priced = []
            for which, theirs, reading in candidates:
                imp = dollar_impact(metric, ours["value"], theirs, base)
                priced.append((imp["amount"] if imp else ZERO, which, theirs, reading, imp))
            if priced:
                priced.sort(key=lambda p: p[0], reverse=True)
                amount, which, theirs, reading, imp = priced[0]
                line["impact"] = imp
                line["against"] = which
                for a in metric.actions:
                    cite = canon.get(a.canon) if a.canon else None
                    suggestions.append({
                        "action": a,
                        "metric": metric,
                        "ours": ours["value"],
                        "theirs": theirs,
                        "against": which,
                        "reading": reading,
                        "peer_n": len(peer_values),
                        "impact": imp,
                        "canon": cite,
                        "decision": decided.get(a.key),
                    })  # fmt: skip
        lines.append(line)
    suggestions.sort(key=_rank)
    return {"profile": prof, "base": base, "band": band, "units": units, "lines": lines,
            "suggestions": suggestions, "readings_on_file": len(rows)}  # fmt: skip


def _rank(s: dict) -> tuple:
    """Priced annual gaps first, largest first; then one-time cash; then unpriced gaps.
    Declined suggestions sink to the end."""
    declined = bool(s["decision"] and s["decision"]["decision"] == "decline")
    imp = s["impact"]
    if imp and imp["kind"] == "annual":
        return (declined, 0, -imp["amount"])
    if imp:
        return (declined, 1, -imp["amount"])
    return (declined, 2, 0)


def decide(conn, property_id: uuid.UUID, *, metric: str, action_key: str, decision: str,
           note: str | None = None) -> uuid.UUID:  # fmt: skip
    m = M.BY_KEY.get(metric)
    if m is None or action_key not in {a.key for a in m.actions}:
        raise BenchmarkRefused("That suggestion is not one the platform offers.")
    if decision not in DECISION_WORDS:
        raise BenchmarkRefused("Please choose accept, defer or decline.")
    return _q(
        conn,
        "INSERT INTO benchmark.decision (property_id, metric, action_key, decision, note) "
        "VALUES (:p, :m, :a, :d, :n) RETURNING id",
        p=property_id,
        m=metric,
        a=action_key,
        d=decision,
        n=(note or "").strip()[:300] or None,
    ).scalar_one()


# The portfolio ---------------------------------------------------------------------------------


def portfolio(conn, property_ids: list[uuid.UUID], *, today: date, unit_types: list[str],
              owed: dict | None = None) -> dict:  # fmt: skip
    """Every property in view against its benchmarks, each measured against the others of
    its class as its peer cohort, and the portfolio's improvement list in rank order."""
    # Everything is gathered for all properties at once, one grouped query per figure
    # (decision 0070), then measured property by property in memory.
    ids = list(property_ids)
    profiles = _profiles(conn, ids)
    raws = _gather(conn, ids, today=today, unit_types=unit_types, owed=owed)
    canon = canon_on_file(conn)
    decided = _decisions_many(conn, ids)
    comps = market.comps_many(conn, ids, today)
    readings: dict[tuple[str, str], list[dict]] = {}
    figures, bases, classes = {}, {}, {}
    for pid in ids:
        classes[pid] = profiles[pid]["asset_class"]
        bases[pid] = actuals(conn, pid, today=today, unit_types=unit_types, raw=raws[pid])
        figures[pid] = bases[pid]["metrics"]
    # Each class's figures, metric by metric, gathered once; a property's peers are its
    # class less itself.
    by_class: dict[str, dict[str, list[tuple[uuid.UUID, Decimal]]]] = {}
    for pid in ids:
        cls = by_class.setdefault(classes[pid], {})
        for k, v in figures[pid].items():
            if v["value"] is not None:
                cls.setdefault(k, []).append((pid, v["value"]))
    out, all_suggestions = [], []
    for pid in ids:
        peers = {
            k: [value for other, value in pairs if other != pid]
            for k, pairs in by_class[classes[pid]].items()
        }
        # Each property is measured once (decision 0070), not again inside variance.
        prof = profiles[pid]
        key = (prof["asset_class"], prof["region"])
        if key not in readings:
            readings[key] = _readings_for(conn, *key)
        ctx = {"profile": prof, "readings": readings[key], "canon": canon,
               "decided": decided.get(pid, {}), "comps": comps.get(pid, [])}  # fmt: skip
        v = variance(conn, pid, today=today, unit_types=unit_types, peers=peers,
                     base=bases[pid], ctx=ctx)  # fmt: skip
        out.append(v)
        for s in v["suggestions"]:
            all_suggestions.append({**s, "property": v["profile"]})
    all_suggestions.sort(key=_rank)
    # Gaps overlap (occupancy, rent and expense all move NOI), so they are ranked, never added.
    return {"properties": out, "suggestions": all_suggestions,
            "gaps": _one_per_gap(all_suggestions)}  # fmt: skip


def _one_per_gap(suggestions: list[dict]) -> list[dict]:
    """A gap is counted once however many actions address it."""
    seen, out = set(), []
    for s in suggestions:
        key = (s.get("property", {}).get("id"), s["metric"].key)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out
