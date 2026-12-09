"""Market comparables (decision 0035): the comparable properties each property is measured
against, the dated readings of what they charge and how full they are, and the market
figures drawn from them.

A reading counts toward the market figure while it is fresh (observed within FRESH_DAYS);
an older one is still shown, marked stale, and left out. A market figure is shown only
from MIN_COMPS fresh readings, so one phone call never stands in for a market. Nothing is
estimated: every market figure names how many comps it rests on and how old they are.

Functions take a SQLAlchemy connection or session already in the caller's role, so the
console's writes run under row-level security like every other screen.
"""

from __future__ import annotations

import csv
import io
import statistics
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

FRESH_DAYS = 90
MIN_COMPS = 3
SOURCES = (
    ("call", "Phone call"),
    ("visit", "Site visit"),
    ("website", "Website"),
    ("listing", "Listing"),
    ("report", "Market report"),
    ("feed", "Data feed"),
)
SOURCE_WORDS = dict(SOURCES)
CSV_COLUMNS = ("comp_name", "observed_on", "rent", "occupancy", "source", "source_note")
LONGEST_IMPORT = 2000  # rows


class MarketRefused(ValueError):
    """A comp or reading the platform will not record, with the reason in plain words."""


@dataclass(frozen=True)
class Reading:
    comp_name: str
    observed_on: date
    rent: Decimal | None
    occupancy: Decimal | None
    source: str
    source_note: str | None


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


# Comps and readings -------------------------------------------------------------------------


def add_comp(conn, property_id: uuid.UUID, *, name: str, **facts) -> uuid.UUID:
    name = (name or "").strip()
    if not name:
        raise MarketRefused("A comp needs its name.")
    taken = _q(
        conn,
        "SELECT id, removed_at FROM market.comp WHERE property_id = :p AND lower(name) = lower(:n)",
        p=property_id,
        n=name,
    ).one_or_none()
    if taken is not None and taken.removed_at is None:
        raise MarketRefused(f"{name} is already a comp for this property.")
    if taken is not None:  # brought back, with its history
        _q(conn, "UPDATE market.comp SET removed_at = NULL WHERE id = :c", c=taken.id)
        return taken.id
    allowed = ("operator", "locality", "region", "distance_mi", "units", "year_built",
               "age_qualified", "notes")  # fmt: skip
    values = {k: facts.get(k) for k in allowed}
    return _q(
        conn,
        "INSERT INTO market.comp (property_id, name, operator, locality, region, distance_mi, "
        "units, year_built, age_qualified, notes) VALUES (:p, :n, :operator, :locality, "
        ":region, :distance_mi, :units, :year_built, :age_qualified, :notes) RETURNING id",
        p=property_id,
        n=name,
        **values,
    ).scalar_one()


def remove_comp(conn, property_id: uuid.UUID, comp_id: uuid.UUID) -> None:
    """Take a comp out of the set. Its readings stay on the record."""
    done = _q(
        conn,
        "UPDATE market.comp SET removed_at = clock_timestamp() WHERE id = :c "
        "AND property_id = :p AND removed_at IS NULL RETURNING id",
        c=comp_id,
        p=property_id,
    ).one_or_none()
    if done is None:
        raise MarketRefused("That comp is not in this property's set.")


def _check(observed_on: date, rent, occupancy, source: str, today: date) -> None:
    if source not in SOURCE_WORDS:
        raise MarketRefused("Please say where the reading came from.")
    if rent is None and occupancy is None:
        raise MarketRefused("A reading needs a rent, an occupancy or both.")
    if observed_on > today:
        raise MarketRefused("A reading cannot be dated in the future.")
    if rent is not None and not (Decimal(0) < rent < Decimal(100000)):
        raise MarketRefused("Rent must be a monthly amount above zero.")
    if occupancy is not None and not (Decimal(0) <= occupancy <= Decimal(100)):
        raise MarketRefused("Occupancy is a percentage from 0 to 100.")


def record(
    conn,
    property_id: uuid.UUID,
    comp_id: uuid.UUID,
    *,
    observed_on: date,
    rent: Decimal | None,
    occupancy: Decimal | None,
    source: str,
    source_note: str | None = None,
    today: date,
) -> uuid.UUID:
    _check(observed_on, rent, occupancy, source, today)
    live = _q(
        conn,
        "SELECT 1 FROM market.comp WHERE id = :c AND property_id = :p AND removed_at IS NULL",
        c=comp_id,
        p=property_id,
    ).one_or_none()
    if live is None:
        raise MarketRefused("That comp is not in this property's set.")
    return _q(
        conn,
        "INSERT INTO market.observation (comp_id, property_id, observed_on, rent, "
        "occupancy_pct, source, source_note) VALUES (:c, :p, :d, :r, :o, :s, :n) RETURNING id",
        c=comp_id,
        p=property_id,
        d=observed_on,
        r=rent,
        o=occupancy,
        s=source,
        n=(source_note or "").strip()[:300] or None,
    ).scalar_one()


def _amount(raw: str | None, what: str) -> Decimal | None:
    raw = (raw or "").replace("$", "").replace(",", "").replace("%", "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation:
        raise MarketRefused(f"{what} {raw!r} is not a number.") from None


def parse_readings(raw: str, today: date) -> list[Reading]:
    """Rows of comp_name, observed_on, rent, occupancy, source, source_note. All or nothing:
    one bad row refuses the file, naming the row."""
    rows = list(csv.DictReader(io.StringIO(raw.strip())))
    if not rows:
        raise MarketRefused("The file has no rows under its header.")
    missing = [c for c in CSV_COLUMNS[:5] if c not in (rows[0].keys() or [])]
    if missing:
        raise MarketRefused(f"The header is missing {', '.join(missing)}.")
    if len(rows) > LONGEST_IMPORT:
        raise MarketRefused(f"A file can hold at most {LONGEST_IMPORT:,} readings.")
    out = []
    for n, row in enumerate(rows, start=2):
        try:
            name = (row.get("comp_name") or "").strip()
            if not name:
                raise MarketRefused("The comp name is blank.")
            try:
                observed = date.fromisoformat((row.get("observed_on") or "").strip())
            except ValueError:
                raise MarketRefused("The date must be written YYYY-MM-DD.") from None
            reading = Reading(
                comp_name=name,
                observed_on=observed,
                rent=_amount(row.get("rent"), "Rent"),
                occupancy=_amount(row.get("occupancy"), "Occupancy"),
                source=(row.get("source") or "").strip().lower(),
                source_note=(row.get("source_note") or "").strip() or None,
            )
            _check(reading.observed_on, reading.rent, reading.occupancy, reading.source, today)
        except MarketRefused as why:
            raise MarketRefused(f"Row {n}: {why}") from None
        out.append(reading)
    return out


def import_readings(conn, property_id: uuid.UUID, raw: str, *, today: date) -> dict:
    """Record every reading in the file. A comp named in the file and not yet in the set is
    added to it, so a market report can be loaded in one step."""
    readings = parse_readings(raw, today)
    comps = {
        r.name.lower(): r.id
        for r in _q(
            conn,
            "SELECT id, name FROM market.comp WHERE property_id = :p AND removed_at IS NULL",
            p=property_id,
        )
    }
    added = 0
    for r in readings:
        key = r.comp_name.lower()
        if key not in comps:
            comps[key] = add_comp(conn, property_id, name=r.comp_name)
            added += 1
        record(
            conn,
            property_id,
            comps[key],
            observed_on=r.observed_on,
            rent=r.rent,
            occupancy=r.occupancy,
            source=r.source,
            source_note=r.source_note,
            today=today,
        )
    return {"readings": len(readings), "comps_added": added}


# What the screens read ----------------------------------------------------------------------


def comps(conn, property_id: uuid.UUID, today: date) -> list[dict]:
    """Every comp in the set with its latest rent and occupancy, freshest first."""
    return comps_many(conn, [property_id], today).get(property_id, [])


def comps_many(conn, property_ids: list[uuid.UUID], today: date) -> dict[uuid.UUID, list[dict]]:
    """Each property's comps, as `comps` gives them, in one query for all of them (a
    portfolio view, decision 0070)."""
    cutoff = today - timedelta(days=FRESH_DAYS)
    out: dict[uuid.UUID, list[dict]] = {}
    for r in _q(
        conn,
        "SELECT c.property_id, c.id, c.name, c.operator, c.locality, c.region, c.distance_mi, "
        "c.units, c.year_built, c.age_qualified, c.notes, l.rent, l.rent_on, l.rent_source, "
        "l.occupancy_pct, l.occupancy_on, l.occupancy_source, l.observed_on, "
        "(SELECT count(*) FROM market.observation o WHERE o.comp_id = c.id) AS readings "
        "FROM market.comp c JOIN market.latest l ON l.comp_id = c.id "
        "WHERE c.property_id = ANY(:p) AND c.removed_at IS NULL "
        "ORDER BY c.property_id, l.observed_on DESC NULLS LAST, c.name",
        p=list(property_ids),
    ).mappings():
        row = dict(r)
        pid = row.pop("property_id")
        row["rent_fresh"] = row["rent_on"] is not None and row["rent_on"] >= cutoff
        row["occupancy_fresh"] = row["occupancy_on"] is not None and row["occupancy_on"] >= cutoff
        row["stale"] = row["observed_on"] is not None and not (
            row["rent_fresh"] or row["occupancy_fresh"]
        )
        row["age_days"] = (today - row["observed_on"]).days if row["observed_on"] else None
        out.setdefault(pid, []).append(row)
    return out


def readings(conn, property_id: uuid.UUID, limit: int = 25) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT o.observed_on, o.rent, o.occupancy_pct, o.source, o.source_note, "
            "o.entered_at, o.entered_by, c.name FROM market.observation o "
            "JOIN market.comp c ON c.id = o.comp_id WHERE o.property_id = :p "
            "ORDER BY o.observed_on DESC, o.entered_at DESC LIMIT :n",
            p=property_id,
            n=limit,
        ).mappings()
    ]


def subject(conn, property_id: uuid.UUID, unit_types: list[str]) -> dict:
    """The property's own figures on the comps' terms: average base rent on current leases
    (home site or apartment rent, not fees) and occupancy today."""
    return subjects(conn, [property_id], unit_types)[property_id]


def subjects(conn, property_ids: list[uuid.UUID], unit_types: list[str],
             rents: dict | None = None) -> dict:  # fmt: skip
    """`subject` for every property named, in two queries for all of them (decision 0070).
    `rents` is property to average base rent where the caller has already read it."""
    ids = list(property_ids)
    rents = (
        rents
        if rents is not None
        else dict(
            _q(
                conn,
                "SELECT a.property_id, avg(cs.amount) FROM agreement.charge_schedule cs "
                "JOIN agreement.agreement a ON a.id = cs.agreement_id "
                "WHERE a.property_id = ANY(:p) "
                "AND a.status NOT IN ('ended', 'cancelled') AND cs.frequency = 'monthly' "
                "AND cs.code NOT LIKE 'amenity\\_%' "
                "AND cs.code IN ('lot_rent', 'rent') AND cs.effective @> current_date "
                "GROUP BY a.property_id",
                p=ids,
            ).all()
        )
    )
    counts = {
        r.property_id: (r.units, r.occupied)
        for r in _q(
            conn,
            "SELECT s.property_id, count(*) AS units, count(*) FILTER (WHERE EXISTS ("
            "  SELECT 1 FROM inventory.occupancy_claim oc WHERE oc.space_id = s.id "
            "  AND oc.released_at IS NULL AND oc.during @> now())) AS occupied "
            "FROM inventory.space s WHERE s.property_id = ANY(:p) "
            "AND s.space_type::text = ANY(:u) AND s.retired_at IS NULL GROUP BY s.property_id",
            p=ids,
            u=unit_types,
        )
    }
    out = {}
    for pid in ids:
        units, occupied = counts.get(pid, (0, 0))
        rent = rents.get(pid)
        out[pid] = {
            "rent": rent.quantize(Decimal("0.01")) if rent is not None else None,
            "occupancy": Decimal(occupied) / Decimal(units) * 100 if units else None,
            "units": units,
            "occupied": occupied,
        }
    return out


def _median(values: list[Decimal]) -> Decimal | None:
    return Decimal(statistics.median(values)) if values else None


def market_of(rows: list[dict]) -> dict:
    """The market figures from a comp set: averages over fresh readings only, each with the
    count it rests on, and shown only from MIN_COMPS."""
    rents = [r["rent"] for r in rows if r["rent_fresh"]]
    occs = [r["occupancy_pct"] for r in rows if r["occupancy_fresh"]]
    fresh = [r for r in rows if r["rent_fresh"] or r["occupancy_fresh"]]
    oldest = max((r["age_days"] for r in fresh), default=None)
    return {
        "rent": (sum(rents) / len(rents)).quantize(Decimal("0.01"))
        if len(rents) >= MIN_COMPS
        else None,
        "rent_median": _median(rents) if len(rents) >= MIN_COMPS else None,
        "rent_low": min(rents) if len(rents) >= MIN_COMPS else None,
        "rent_high": max(rents) if len(rents) >= MIN_COMPS else None,
        "rent_n": len(rents),
        "occupancy": (sum(occs) / len(occs)) if len(occs) >= MIN_COMPS else None,
        "occupancy_n": len(occs),
        "fresh": len(fresh),
        "total": len(rows),
        "stale": sum(1 for r in rows if r["stale"]),
        "oldest_days": oldest,
    }


def position(subj: dict, market: dict) -> dict:
    """The property against its market: rent difference and index, occupancy in points."""
    out = {"rent_gap": None, "rent_index": None, "occupancy_gap": None}
    if subj["rent"] is not None and market["rent"]:
        out["rent_gap"] = subj["rent"] - market["rent"]
        out["rent_index"] = subj["rent"] / market["rent"] * 100
    if subj["occupancy"] is not None and market["occupancy"] is not None:
        out["occupancy_gap"] = subj["occupancy"] - market["occupancy"]
    return out


def summary(conn, property_id: uuid.UUID, *, today: date, unit_types: list[str]) -> dict:
    rows = comps(conn, property_id, today)
    subj = subject(conn, property_id, unit_types)
    market = market_of(rows)
    return {"comps": rows, "subject": subj, "market": market, "position": position(subj, market)}
