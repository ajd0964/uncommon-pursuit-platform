"""Peak-load benchmark for the single ledger: the monthly rent run and the night audit.

Each posting goes through the forked library and the platform's posting context, under the
integrity triggers and the chain, exactly as production postings will.

    uv run python -m bench.ledger_load --lots 10000 --rooms 2000

DATABASE_URL must point at a migrated, disposable database: the benchmark writes to it.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass

from python_accounting.transactions import ClientInvoice
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.db import database_url
from upp.entity import EntityKind, create_entity
from upp.ledger import ledger_engine, unit_of_work, verify_chain
from upp.ledger.books import open_books, post, use_books

# Provisional targets, a ruling held for the owner's veto (see docs/decisions/0003).
TARGETS = {"rent_run_seconds_per_10000": 600.0, "night_audit_seconds_per_2000": 300.0}


@dataclass
class Run:
    name: str
    postings: int
    batch_size: int
    seconds: float
    per_second: float
    p50_ms: float
    p95_ms: float
    p99_ms: float


def _entity(url: str, code: str, name: str):
    eng = create_engine(url)
    with Session(eng) as s:
        e = create_entity(s, shortcode=code, legal_name=name, kind=EntityKind.PROPERTY).id
        s.commit()
    eng.dispose()
    return e


def run_batch(
    engine,
    entity_id,
    name,
    count,
    *,
    revenue,
    receivable,
    amount,
    subledger,
    batch_size=1,
    label="run",
) -> Run:
    """Post `count` single-line invoices, `batch_size` postings per unit of work (one
    database transaction). Production posts one charge per unit of work; larger units show
    the cost of holding the chain lock longer."""
    with unit_of_work(engine) as s:
        open_books(s, entity_id, name)
    timings: list[float] = []
    start = time.perf_counter()
    done = 0
    while done < count:
        size = min(batch_size, count - done)
        with unit_of_work(engine) as s:
            books = use_books(s, entity_id)
            for _ in range(size):
                t0 = time.perf_counter()
                post(
                    s,
                    ClientInvoice,
                    books[receivable],
                    [(books[revenue], amount)],
                    narration=f"{label} {done + 1}",
                    subledger=subledger,
                    property_id=entity_id,
                )
                timings.append((time.perf_counter() - t0) * 1000)
                done += 1
    seconds = time.perf_counter() - start
    q = statistics.quantiles(timings, n=100) if len(timings) >= 2 else timings * 99
    return Run(
        label,
        count,
        batch_size,
        round(seconds, 2),
        round(count / seconds, 1),
        round(q[49], 2),
        round(q[94], 2),
        round(q[98], 2),
    )


def _worker(args):
    url, code, count, batch = args
    engine = ledger_engine(url)
    try:
        return run_batch(
            engine,
            _entity(url, code, f"Parallel {code}"),
            f"Parallel {code}",
            count,
            revenue="Lot rent",
            receivable="Resident receivables",
            amount="650.00",
            subledger="receivables",
            batch_size=batch,
            label=f"parallel_{code}",
        )
    finally:
        engine.dispose()


def parallel_rent_run(url, total, workers, batch) -> dict:
    """Several properties' rent runs at once: measures contention on the chain lock."""
    from concurrent.futures import ProcessPoolExecutor

    per = total // workers
    tag = f"{batch:02d}"[-2:]
    start = time.perf_counter()
    with ProcessPoolExecutor(workers) as pool:
        runs = list(pool.map(_worker, [(url, f"P{tag}{i}", per, batch) for i in range(workers)]))
    seconds = time.perf_counter() - start
    return {
        "workers": workers,
        "postings": per * workers,
        "unit_size": batch,
        "seconds": round(seconds, 2),
        "per_second": round(per * workers / seconds, 1),
        "worst_p99_ms": max(r.p99_ms for r in runs),
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--lots", type=int, default=10000)
    p.add_argument("--rooms", type=int, default=2000)
    p.add_argument("--batch", type=int, default=1, help="postings per unit of work")
    p.add_argument(
        "--workers",
        type=int,
        default=0,
        help="also run a parallel rent run of --lots postings over N processes",
    )
    args = p.parse_args(argv)
    url = database_url()
    engine = ledger_engine(url)

    rent = run_batch(
        engine,
        _entity(url, "BRR", "Rent run benchmark"),
        "Rent run benchmark",
        args.lots,
        revenue="Lot rent",
        receivable="Resident receivables",
        amount="650.00",
        subledger="receivables",
        batch_size=args.batch,
        label="rent_run",
    )
    audit = run_batch(
        engine,
        _entity(url, "BNA", "Night audit benchmark"),
        "Night audit benchmark",
        args.rooms,
        revenue="Rooms revenue",
        receivable="Guest ledger",
        amount="189.00",
        subledger="folio",
        batch_size=args.batch,
        label="night_audit",
    )

    parallel = parallel_rent_run(url, args.lots, args.workers, args.batch) if args.workers else None

    t0 = time.perf_counter()
    with engine.connect() as c:
        problems = verify_chain(c)
        links = c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one()
    verify_seconds = round(time.perf_counter() - t0, 2)
    engine.dispose()

    rent_scaled = rent.seconds * 10000 / rent.postings
    audit_scaled = audit.seconds * 2000 / audit.postings
    report = {
        "runs": [asdict(rent), asdict(audit)],
        "parallel_rent_run": parallel,
        "chain": {"links": links, "problems": len(problems), "verify_seconds": verify_seconds},
        "targets": TARGETS,
        "scaled": {
            "rent_run_seconds_per_10000": round(rent_scaled, 1),
            "night_audit_seconds_per_2000": round(audit_scaled, 1),
        },
        "meets_targets": rent_scaled <= TARGETS["rent_run_seconds_per_10000"]
        and audit_scaled <= TARGETS["night_audit_seconds_per_2000"]
        and not problems,
    }
    json.dump(report, sys.stdout, indent=2)
    print()
    return 0 if report["meets_targets"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
