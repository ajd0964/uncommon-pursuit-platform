"""Verify the ledger hash chain. Exit status 0 when intact, 1 when any problem is found,
so a scheduler can alert on it:  python -m upp.ledger.verify"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import Session

from upp.db import database_url


@dataclass(frozen=True)
class ChainProblem:
    seq: int | None
    ledger_id: int
    problem: str


def verify_chain(bind: Session | Connection) -> list[ChainProblem]:
    rows = bind.execute(text("SELECT seq, ledger_id, problem FROM ledger.verify_chain()"))
    return [ChainProblem(*r) for r in rows]


def main() -> int:
    engine = create_engine(database_url())
    with engine.connect() as connection:
        problems = verify_chain(connection)
        links = connection.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one()
    for p in problems:
        print(f"seq={p.seq} ledger_id={p.ledger_id}: {p.problem}", file=sys.stderr)
    print(f"ledger chain: {links} links, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
