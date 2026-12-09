"""A synthetic portfolio at the platform's design scale: 100,000 units across all four asset
classes, for the scale benchmark (decision 0070).

Every property is a real entity with its own books (opened through the forked library), its
spaces on the one space tree, its residents, guests and tenants as parties with roles, and
its agreements with their claims on the one calendar and their charge lines. Rows go in with
every trigger live (audit trail, claim and tree checks), set-based per property, so the data
is shaped exactly as the platform writes it. Ledger history is not inserted here: it is
posted through the real rent run and night audit by `bench.scale`.

    uv run python -m bench.portfolio --units 100000

DATABASE_URL must point at a migrated, disposable database. Names, addresses and companies
are invented; nothing here is a real person or property.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date

from python_accounting.models import Account
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.db import database_url
from upp.entity import EntityKind, create_entity
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import open_books


@dataclass(frozen=True)
class AssetClass:
    """One asset class's share of the portfolio and the shape of its properties."""

    key: str
    asset_class: str
    prefix: str
    share: float  # of all units
    size: int  # units per property
    occupancy: float
    region: str
    time_zone: str


# The mix is a ruling held for the owner's veto (decision 0070): the portfolio's real
# counts replace it once the property list is fixed.
MIX = (
    AssetClass("mh", "manufactured_housing", "M", 0.40, 250, 0.93, "MI", "America/Detroit"),
    AssetClass("mf", "multifamily", "F", 0.40, 250, 0.95, "TX", "America/Chicago"),
    AssetClass("mu", "mixed_use", "X", 0.05, 100, 0.92, "CO", "America/Denver"),
    AssetClass("hosp", "hospitality", "H", 0.15, 200, 0.78, "FL", "America/New_York"),
)

AS_OF = date(2026, 12, 1)
# The library stores account names in title case; charge lines name them as stored.
EXTRA_ACCOUNTS = {
    "Apartment rent": Account.AccountType.OPERATING_REVENUE,
    "Commercial rent": Account.AccountType.OPERATING_REVENUE,
}


def plan(units: int) -> list[tuple[AssetClass, int, int]]:
    """(class, property number, units at the property) for every property."""
    out = []
    for ac in MIX:
        total = round(units * ac.share)
        n, rest = divmod(total, ac.size)
        sizes = [ac.size] * n + ([rest] if rest else [])
        out += [(ac, i + 1, size) for i, size in enumerate(sizes)]
    return out


# One statement per table, keyed by a temporary map of generated ids, so a 250-unit
# property is a handful of round trips rather than a thousand.
_MAP = """
CREATE TEMP TABLE m ON COMMIT DROP AS
SELECT g AS n,
       governance.uuid_v7() AS space_id,
       CASE WHEN g <= :occupied THEN governance.uuid_v7() END AS party_id,
       CASE WHEN g <= :occupied THEN governance.uuid_v7() END AS agreement_id,
       CASE WHEN g <= :occupied THEN governance.uuid_v7() END AS claim_id,
       (CASE WHEN :cls = 'mixed_use' AND g % 5 = 0 THEN 'suite' ELSE 'unit' END) AS kind,
       (CAST(:as_of AS date) - ((g * 37) % 2900))::date AS since
  FROM generate_series(1, :n) g
"""

_PEOPLE_GIVEN = [
    "Avery",
    "Blake",
    "Casey",
    "Devon",
    "Emerson",
    "Finley",
    "Harper",
    "Jordan",
    "Kendall",
    "Logan",
    "Morgan",
    "Parker",
    "Quinn",
    "Reese",
    "Riley",
    "Rowan",
    "Sage",
    "Skyler",
    "Taylor",
    "Tatum",
]
_PEOPLE_FAMILY = [
    "Abbott",
    "Barrow",
    "Calder",
    "Dalton",
    "Ellery",
    "Fairbanks",
    "Garland",
    "Hollis",
    "Ingram",
    "Jessup",
    "Kimball",
    "Lockhart",
    "Merritt",
    "Norwood",
    "Oakley",
    "Prescott",
    "Radcliffe",
    "Sterling",
    "Thornton",
    "Whitaker",
]


def _load_property(url: str, ac: AssetClass, number: int, size: int) -> dict:
    t0 = time.perf_counter()
    plain = create_engine(url)
    code = f"{ac.prefix}{number:03d}"
    occupied = int(size * ac.occupancy)
    hotel = ac.asset_class == "hospitality"
    space_type = {
        "manufactured_housing": "lot",
        "multifamily": "apartment",
        "mixed_use": "apartment",
        "hospitality": "hotel_room",
    }[ac.asset_class]
    mode = {"lot": "lot_lease", "apartment": "long_term_lease", "hotel_room": "nightly"}[space_type]
    reason = {"lot": "lot_lease", "apartment": "lease", "hotel_room": "reservation"}[space_type]
    a_type = {"lot": "lot_lease", "apartment": "residential_lease", "hotel_room": "reservation"}[
        space_type
    ]
    account = {"lot": "Lot rent", "apartment": "Apartment Rent", "hotel_room": "Rooms revenue"}[
        space_type
    ]
    with Session(plain) as s:
        prop = create_entity(
            s,
            shortcode=code,
            legal_name=f"Synthetic {ac.asset_class.replace('_', ' ').title()} {number:03d} LLC",
            display_name=f"Synthetic {ac.key.upper()} {number:03d}",
            kind=EntityKind.PROPERTY,
        ).id
        p = {
            "p": prop,
            "n": size,
            "occupied": occupied,
            "cls": ac.asset_class,
            "as_of": AS_OF,
            "jur": f"US-{ac.region}",
        }
        x = s.execute
        x(
            text(
                "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
                "address_line1, locality, region, postal_code, jurisdiction, time_zone) VALUES "
                "(:p, :cls, :addr, 'Synthetic', :r, '00000', :jur, :tz)"
            ),
            {**p, "addr": f"{number} Synthetic Way", "r": ac.region, "tz": ac.time_zone},
        )
        cat = x(
            text(
                "INSERT INTO inventory.space_category (property_id, code, name, bedrooms) "
                "VALUES (:p, 'STD', 'Standard', 2) RETURNING id"
            ),
            p,
        ).scalar_one()
        x(text(_MAP), p)
        x(
            text(
                "INSERT INTO inventory.space (id, property_id, space_type, code, category_id, "
                "occupancy_modes) SELECT space_id, :p, "
                "CASE WHEN kind = 'suite' THEN 'retail_suite' ELSE CAST(:st AS "
                "inventory.space_type) END, "
                "CASE WHEN kind = 'suite' THEN 'S' ELSE '' END || lpad(n::text, 4, '0'), :cat, "
                "CASE WHEN kind = 'suite' THEN '{commercial}' ELSE CAST(:mode AS "
                "inventory.occupancy_mode[]) END FROM m"
            ),
            {**p, "st": space_type, "cat": cat, "mode": "{" + mode + "}"},
        )
        x(
            text(
                "INSERT INTO identity.party (id, kind, given_name, family_name, "
                "organization_name, registered_entity_id) SELECT party_id, "
                "CAST(CASE WHEN kind = 'suite' THEN 'organization' ELSE 'person' END "
                "AS identity.party_kind), "
                "CASE WHEN kind = 'unit' THEN (CAST(:given AS text[]))[1 + n % 20] END, "
                "CASE WHEN kind = 'unit' THEN (CAST(:family AS text[]))[1 + (n / 20) % 20] END, "
                "CASE WHEN kind = 'suite' THEN 'Synthetic Tenant ' || n || ' Co' END, :p "
                "FROM m WHERE party_id IS NOT NULL"
            ),
            {**p, "given": _PEOPLE_GIVEN, "family": _PEOPLE_FAMILY},
        )
        x(
            text(
                "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
                "SELECT party_id, CAST(:role AS identity.role_kind), :p, "
                "tstzrange(since::timestamptz, NULL) FROM m WHERE party_id IS NOT NULL"
            ),
            {**p, "role": "guest" if hotel else "resident"},
        )
        x(
            text(
                "INSERT INTO agreement.agreement (id, type, status, issuing_entity_id, "
                "property_id, jurisdiction, reference, activated_at) SELECT agreement_id, "
                "CASE WHEN kind = 'suite' THEN 'commercial_lease' ELSE CAST(:at AS "
                "agreement.agreement_type) END, 'active', :p, :p, :jur, "
                ":code || '-' || lpad(n::text, 5, '0'), since::timestamptz "
                "FROM m WHERE agreement_id IS NOT NULL"
            ),
            {**p, "at": a_type, "code": code},
        )
        x(
            text(
                "INSERT INTO agreement.agreement_party (agreement_id, party_id, role, valid) "
                "SELECT agreement_id, party_id, CAST(:role AS agreement.party_role), "
                "daterange(since, NULL) FROM m WHERE agreement_id IS NOT NULL"
            ),
            {**p, "role": "guest" if hotel else "lessee"},
        )
        # A hotel's guests are in house tonight for a stay around the as-of date; a lease
        # holds its space from move-in with no end.
        x(
            text(
                "INSERT INTO inventory.occupancy_claim (id, space_id, during, reason, "
                "agreement_id) SELECT claim_id, space_id, CASE WHEN :hotel THEN "
                "tstzrange((CAST(:as_of AS date) - (n % 3))::timestamptz, "
                "(CAST(:as_of AS date) + 1 + (n % 4))::timestamptz) "
                "ELSE tstzrange(since::timestamptz, NULL) END, "
                "CASE WHEN kind = 'suite' THEN 'commercial_lease' ELSE CAST(:reason AS "
                "inventory.claim_reason) END, agreement_id FROM m WHERE claim_id IS NOT NULL"
            ),
            {**p, "hotel": hotel, "reason": reason},
        )
        x(
            text(
                "INSERT INTO agreement.agreement_space (agreement_id, space_id, claim_id) "
                "SELECT agreement_id, space_id, claim_id FROM m WHERE claim_id IS NOT NULL"
            )
        )
        x(
            text(
                "INSERT INTO agreement.charge_schedule (agreement_id, code, description, amount, "
                "frequency, due_day, ledger_account, effective) SELECT agreement_id, "
                "CASE WHEN :hotel THEN 'room' WHEN kind = 'suite' THEN 'base_rent' "
                "ELSE 'rent' END, "
                "CASE WHEN :hotel THEN 'Room night' WHEN kind = 'suite' THEN 'Base rent' "
                "ELSE :desc END, "
                "CASE WHEN :hotel THEN 149 + (n % 7) * 20 WHEN kind = 'suite' THEN 2400 + "
                "(n % 9) * 150 ELSE :base + (n % 11) * 15 END, "
                "CASE WHEN :hotel THEN 'nightly' ELSE 'monthly' END::agreement.charge_frequency, "
                "CASE WHEN :hotel THEN NULL ELSE 1 END, "
                "CASE WHEN kind = 'suite' THEN 'Commercial Rent' ELSE :acct END, "
                "daterange(since, NULL) FROM m WHERE agreement_id IS NOT NULL"
            ),
            {
                **p,
                "hotel": hotel,
                "acct": account,
                "desc": "Lot rent" if space_type == "lot" else "Rent",
                "base": 650 if space_type == "lot" else 1450,
            },
        )
        s.commit()
    plain.dispose()
    ledger = ledger_engine(url)
    with unit_of_work(ledger) as ls:
        books = open_books(ls, prop, code)
        for name, kind in EXTRA_ACCOUNTS.items():
            ls.add(
                Account(
                    name=name,
                    account_type=kind,
                    currency_id=books.currency.id,
                    entity_id=books.ledger_entity.id,
                )
            )
    ledger.dispose()
    return {
        "code": code,
        "class": ac.key,
        "units": size,
        "occupied": occupied,
        "seconds": round(time.perf_counter() - t0, 2),
    }


def _job(args):
    return _load_property(*args)


def build(url: str, units: int, workers: int) -> dict:
    jobs = [(url, ac, n, size) for ac, n, size in plan(units)]
    t0 = time.perf_counter()
    with ProcessPoolExecutor(workers) as pool:
        done = list(pool.map(_job, jobs))
    seconds = round(time.perf_counter() - t0, 1)
    by_class: dict[str, dict] = {}
    for d in done:
        c = by_class.setdefault(d["class"], {"properties": 0, "units": 0, "occupied": 0})
        c["properties"] += 1
        c["units"] += d["units"]
        c["occupied"] += d["occupied"]
    return {
        "properties": len(done),
        "units": sum(d["units"] for d in done),
        "by_class": by_class,
        "seconds": seconds,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--units", type=int, default=100_000)
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args(argv)
    report = build(database_url(), args.units, args.workers)
    json.dump(report, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
