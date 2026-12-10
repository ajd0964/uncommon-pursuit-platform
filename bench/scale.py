"""The scale benchmark (decision 0070): the platform's heavy paths over a 100,000-unit
portfolio built by `bench.portfolio`.

    uv run python -m bench.portfolio --units 100000
    uv run python -m bench.scale --workers 4 > scale.json

Paths measured, each through the platform's own code with every trigger, row-level security
policy and the chain live:

- the monthly rent run for every residential and commercial line (`run_rent`, per property,
  properties spread over worker processes);
- the night audit for every room in house (modelled below: no night audit service exists
  yet, so a room night posts as a folio charge through the same posting path as rent);
- the month-end close of one property: every agent task prepared, integrity included;
- the team console as a portfolio-wide team member and as a one-community team member,
  page by page, including resident search;
- row-level security counts as the portfolio-wide team member;
- verification of the ledger chain.

DATABASE_URL must point at a disposable database: the benchmark writes to it.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
import warnings
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from decimal import Decimal

from python_accounting.transactions import ClientInvoice
from sqlalchemy import create_engine, text

from upp.db import database_url
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.receivables.service import run_rent

MONTH = date(2026, 12, 1)
NIGHT = date(2026, 12, 1)

# Targets: a ruling held for the owner's veto (decision 0070).
TARGETS = {
    "rent_run_minutes": 30.0,  # every monthly line in the portfolio, start to finish
    "night_audit_minutes": 15.0,  # every room in house, every hotel
    "close_property_seconds": 10.0,  # one property's month-end agent tasks
    "page_one_community_ms": 1500.0,  # any team console page, one community
    "page_portfolio_ms": 3000.0,  # any team console page, portfolio scope
}


def _q(xs: list[float], p: int) -> float:
    if not xs:
        return 0.0
    if len(xs) == 1:
        return xs[0]
    return statistics.quantiles(xs, n=100, method="inclusive")[p - 1]


def _properties(url: str, pattern: str) -> list:
    eng = create_engine(url)
    with eng.connect() as c:
        ids = c.execute(
            text("SELECT id FROM entity.entity WHERE shortcode ~ :p ORDER BY shortcode"),
            {"p": pattern},
        ).scalars()
        out = list(ids)
    eng.dispose()
    return out


# The rent run ---------------------------------------------------------------------------


def _rent_job(args):
    url, prop, month = args
    engine = ledger_engine(url)
    t0 = time.perf_counter()
    try:
        r = run_rent(engine, prop, month)
    finally:
        engine.dispose()
    return r.posted, time.perf_counter() - t0


def rent_run(url: str, workers: int, month: date, limit: int | None) -> dict:
    props = _properties(url, "^[MFX][0-9]{3}$")[:limit]
    t0 = time.perf_counter()
    with ProcessPoolExecutor(workers) as pool:
        done = list(pool.map(_rent_job, [(url, p, month) for p in props]))
    seconds = time.perf_counter() - t0
    posted = sum(d[0] for d in done)
    per_prop = [d[1] for d in done]
    return {
        "month": month.isoformat(),
        "properties": len(props),
        "postings": posted,
        "workers": workers,
        "seconds": round(seconds, 1),
        "per_second": round(posted / seconds, 1) if seconds else 0,
        "property_seconds_p50": round(_q(per_prop, 50), 1),
        "property_seconds_max": round(max(per_prop, default=0), 1),
    }


# The night audit (modelled) -------------------------------------------------------------


def post_room_night(s, stay: dict, night: date) -> None:
    """One room night to the guest's folio: the charge, its posting context and the charge
    record, in one unit of work, as the rent run posts rent."""
    books = use_books(s, stay["property_id"])
    t = draft(
        s,
        ClientInvoice,
        books["Guest ledger"],
        [(books["Rooms revenue"], Decimal(stay["amount"]))],
        narration=f"Room night {night:%Y-%m-%d}",
        when=datetime.combine(night, datetime.min.time()).replace(hour=23),
    )
    record_context(
        s,
        t.id,
        "folio",
        property_id=stay["property_id"],
        space_id=stay["space_id"],
        party_id=stay["party_id"],
        agreement_id=stay["agreement_id"],
    )
    s.connection().execute(
        text(
            "INSERT INTO ledger.charge (agreement_id, charge_schedule_id, property_id, party_id, "
            "code, description, amount, period, due_on, transaction_id) VALUES (:a, :cs, :p, "
            ":pa, 'room', 'Room night', :amt, daterange(:n, :n + 1), :n, :tx)"
        ),
        {
            "a": stay["agreement_id"],
            "cs": stay["schedule_id"],
            "p": stay["property_id"],
            "pa": stay["party_id"],
            "amt": stay["amount"],
            "n": night,
            "tx": t.id,
        },
    )
    t.post(s)


def night_audit_property(engine, prop, night: date) -> int:
    with engine.connect() as c:
        stays = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT a.id AS agreement_id, a.property_id, cs.id AS schedule_id, "
                    "cs.amount, ag.space_id, ap.party_id FROM agreement.agreement a "
                    "JOIN agreement.charge_schedule cs ON cs.agreement_id = a.id "
                    "AND cs.frequency = 'nightly' "
                    "JOIN agreement.agreement_space ag ON ag.agreement_id = a.id "
                    "JOIN inventory.occupancy_claim oc ON oc.id = ag.claim_id "
                    "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id "
                    "AND ap.role = 'guest' "
                    "WHERE a.property_id = :p AND a.status = 'active' "
                    "AND oc.during @> CAST(:n AS date)::timestamptz "
                    "AND NOT EXISTS (SELECT 1 FROM ledger.charge ch WHERE "
                    "ch.charge_schedule_id = cs.id AND ch.period = daterange(:n, :n + 1)) "
                    "ORDER BY a.reference"
                ),
                {"p": prop, "n": night},
            ).mappings()
        ]
    for stay in stays:
        with unit_of_work(engine) as s:
            post_room_night(s, stay, night)
    return len(stays)


def _audit_job(args):
    url, prop, night = args
    engine = ledger_engine(url)
    t0 = time.perf_counter()
    try:
        n = night_audit_property(engine, prop, night)
    finally:
        engine.dispose()
    return n, time.perf_counter() - t0


def night_audit(url: str, workers: int, night: date, limit: int | None) -> dict:
    props = _properties(url, "^H[0-9]{3}$")[:limit]
    t0 = time.perf_counter()
    with ProcessPoolExecutor(workers) as pool:
        done = list(pool.map(_audit_job, [(url, p, night) for p in props]))
    seconds = time.perf_counter() - t0
    posted = sum(d[0] for d in done)
    return {
        "night": night.isoformat(),
        "hotels": len(props),
        "room_nights": posted,
        "workers": workers,
        "seconds": round(seconds, 1),
        "per_second": round(posted / seconds, 1) if seconds else 0,
        "hotel_seconds_max": round(max((d[1] for d in done), default=0), 1),
    }


# The close ------------------------------------------------------------------------------


def close_property(url: str, shortcode: str, month: date) -> dict:
    from upp.close import service as close

    eng = create_engine(url)
    with eng.connect() as c:
        prop = c.execute(
            text("SELECT id FROM entity.entity WHERE shortcode = :s"), {"s": shortcode}
        ).scalar_one()
    run_id = close.open_run(eng, prop, "month", month)
    with eng.connect() as c:
        tasks = close.tasks(c, run_id)
    timings = {}
    t0 = time.perf_counter()
    for t in tasks:
        if not t.get("agent"):
            continue
        t1 = time.perf_counter()
        close.prepare(eng, t["id"])
        timings[t["agent"]] = round(time.perf_counter() - t1, 3)
    total = time.perf_counter() - t0
    eng.dispose()
    return {"property": shortcode, "seconds": round(total, 2), "by_agent": timings}


# The team console -----------------------------------------------------------------------

PAGES = (
    "/team",
    "/team/dashboard",
    "/team/portfolio",
    "/team/properties",
    "/team/residents",
    "/team/residents?q=Hollis",
    "/team/balances",
    "/team/billing",
    "/team/requests",
    "/team/ledger",
    "/team/close",
    "/team/reports",
    "/team/benchmarks",
    "/team/owners",
    "/team/payables",
    "/team/sites",
    "/team/assets",
)


# A portfolio-wide team member (every property) and a one-community team member.
CONSOLE_LOGINS = (
    ("avery@portfolio.example", "portfolio"),
    ("jordan@kingsbrook.example", None),
)


def console(url: str, login: str, scope: str | None, repeats: int) -> dict:
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

    from upp.web.app import create_app
    from upp.web.demo import PASSWORD

    plain, ledger = create_engine(url), ledger_engine(url)
    app = create_app(plain, ledger)
    c = TestClient(app, base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    if scope:
        c.get(f"/team/scope/{scope}")
    out = {}
    for page in PAGES:
        times, status, size = [], None, 0
        for _ in range(repeats):
            t0 = time.perf_counter()
            r = c.get(page)
            times.append((time.perf_counter() - t0) * 1000)
            status, size = r.status_code, len(r.content)
        out[page] = {
            "status": status,
            "kb": round(size / 1024),
            "p50_ms": round(_q(times, 50)),
            "max_ms": round(max(times)),
        }
        print(json.dumps({"login": login, "page": page, **out[page]}), file=sys.stderr)
    plain.dispose()
    ledger.dispose()
    worst = max((v["max_ms"] for v in out.values() if v["status"] == 200), default=0)
    return {"login": login, "scope": scope or "default", "worst_ms": worst, "pages": out}


# Row-level security ---------------------------------------------------------------------


def rls(url: str, login: str) -> dict:
    eng = create_engine(url)
    out = {}
    with eng.connect() as c:
        party = c.execute(
            text("SELECT party_id FROM identity.user_account WHERE login = :l"), {"l": login}
        ).scalar_one()
        token = f"bench-{party}-{uuid.uuid4()}"  # a fresh session each run
        c.execute(
            text(
                "INSERT INTO identity.app_session (user_account_id, token_hash, expires_at) "
                "SELECT id, sha256(convert_to(:t, 'UTF8')), now() + interval '1 hour' "
                "FROM identity.user_account WHERE login = :l"
            ),
            {"t": token, "l": login},
        )
        c.commit()
        for table in (
            "identity.party",
            "agreement.agreement",
            "inventory.space",
            "ledger.charge",
            "ledger.transaction",
        ):
            with c.begin():
                c.execute(text("SET LOCAL ROLE upp_app"))
                c.execute(text("SELECT set_config('upp.session', :t, true)"), {"t": token})
                t0 = time.perf_counter()
                n = c.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                out[table] = {"rows": n, "ms": round((time.perf_counter() - t0) * 1000)}
    eng.dispose()
    return out


# The chain ------------------------------------------------------------------------------


def chain(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        links = c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one()
        t0 = time.perf_counter()
        problems = c.execute(text("SELECT count(*) FROM ledger.verify_chain()")).scalar_one()
        seconds = time.perf_counter() - t0
    eng.dispose()
    return {"links": links, "problems": problems, "verify_seconds": round(seconds, 2)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, default=None, help="properties per path (smoke runs)")
    p.add_argument("--repeats", type=int, default=3, help="requests per console page")
    p.add_argument(
        "--month",
        type=date.fromisoformat,
        default=MONTH,
        help="the rent run's month (a later month measures posting on a longer history)",
    )
    p.add_argument("--console", default="all", help="all, or one sign-in's name (avery, jordan)")
    p.add_argument(
        "--only",
        default="rent,audit,close,console,rls,chain",
        help="comma-separated paths to run",
    )
    args = p.parse_args(argv)
    url = database_url()
    only = set(args.only.split(","))
    report: dict = {"targets": TARGETS}
    if "rent" in only:
        report["rent_run"] = rent_run(url, args.workers, args.month, args.limit)
        print(json.dumps(report["rent_run"]), file=sys.stderr)
    if "audit" in only:
        report["night_audit"] = night_audit(url, args.workers, NIGHT, args.limit)
        print(json.dumps(report["night_audit"]), file=sys.stderr)
    if "close" in only:
        report["close"] = close_property(url, "M001", MONTH)
        print(json.dumps(report["close"]), file=sys.stderr)
    if "console" in only:
        report["console"] = [
            console(url, login, scope, args.repeats)
            for login, scope in CONSOLE_LOGINS
            if args.console in ("all", login.split("@")[0])
        ]
    if "rls" in only:
        report["rls"] = rls(url, "avery@portfolio.example")
    if "chain" in only:
        report["chain"] = chain(url)
    json.dump(report, sys.stdout, indent=2, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
