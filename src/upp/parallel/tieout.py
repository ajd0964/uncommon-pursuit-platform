"""The month-end tie-out against Rent Manager (E08).

Each month end, Rent Manager's export (tenant balances, deposits held, the trial balance) is
filed as a document and its figures recorded as Rent Manager states them. `compare` puts the
platform's figure as of the same date beside each, records the difference, and fixes the run.
Cutover is ready only when the last two month-end runs are consecutive months and both tie
to the cent.

The export's layout is not assumed: `read_csv_figures` takes the column names, because the
Kingsbrook Rent Manager reports and their columns are confirmed from the live system."""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.governance import file_document

CENT = Decimal("0.01")


@dataclass(frozen=True)
class ExternalFigure:
    kind: str  # tenant_balance, deposit_held or gl_balance (debit positive)
    external_key: str
    amount: Decimal
    label: str = ""


def _money(value: str | None) -> Decimal:
    v = (value or "").replace(",", "").replace("$", "").strip()
    if v.startswith("(") and v.endswith(")"):
        v = "-" + v[1:-1]
    return Decimal(v or "0").quantize(CENT)


def read_csv_figures(
    content: bytes,
    *,
    kind: str,
    key_column: str,
    amount_column: str | None = None,
    debit_column: str | None = None,
    credit_column: str | None = None,
    label_column: str | None = None,
) -> list[ExternalFigure]:
    """Read one report of the export. A trial balance may give debit and credit columns;
    the figure is then debit minus credit, the platform's sign."""
    out = []
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        key = (row.get(key_column) or "").strip()
        if not key:
            continue
        if amount_column:
            amount = _money(row[amount_column])
        else:
            amount = _money(row.get(debit_column or "")) - _money(row.get(credit_column or ""))
        label = (row.get(label_column or "") or "").strip()
        out.append(ExternalFigure(kind, key, amount, label))
    return out


def map_tenant(
    session: Session, property_id: uuid.UUID, external_key: str, agreement_id: uuid.UUID
) -> None:
    session.execute(
        text(
            "INSERT INTO parallel.key_map (property_id, kind, external_key, agreement_id) "
            "VALUES (:p, 'tenant', :k, :a)"
        ),
        {"p": property_id, "k": external_key, "a": agreement_id},
    )


def map_gl_account(
    session: Session, property_id: uuid.UUID, external_key: str, ledger_account_name: str
) -> None:
    session.execute(
        text(
            "INSERT INTO parallel.key_map (property_id, kind, external_key, "
            "ledger_account_name) VALUES (:p, 'gl_account', :k, :n)"
        ),
        {"p": property_id, "k": external_key, "n": ledger_account_name},
    )


def file_run(
    session: Session,
    property_id: uuid.UUID,
    as_of: date,
    *,
    export_content: bytes,
    export_name: str,
    figures: list[ExternalFigure],
    actor: str | None = None,
) -> uuid.UUID:
    """File the Rent Manager export and record its figures for one date."""
    set_context(session, actor=actor)
    doc = file_document(
        session,
        property_id,
        title=f"Rent Manager export as of {as_of} ({export_name})",
        media_type="text/csv",
        content=export_content,
        retention_class="financial_statement",
    )
    run = session.execute(
        text(
            "INSERT INTO parallel.run (property_id, as_of, source_document) "
            "VALUES (:p, :d, :doc) RETURNING id"
        ),
        {"p": property_id, "d": as_of, "doc": doc},
    ).scalar_one()
    for f in figures:
        session.execute(
            text(
                "INSERT INTO parallel.external_figure (run_id, kind, external_key, label, "
                "amount) VALUES (:r, :k, :e, :l, :a)"
            ),
            {"r": run, "k": f.kind, "e": f.external_key, "l": f.label, "a": f.amount},
        )
    return run


@dataclass(frozen=True)
class TieOut:
    run_id: uuid.UUID
    tied: bool
    lines: int
    lines_tied: int
    net_difference: Decimal
    exceptions: list[dict]


# The platform's figure as of the end of a date, debit positive.
_PLATFORM = {
    "tenant_balance": (
        "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
        "WHERE agreement_id = :a AND account_type = 'RECEIVABLE' AND transaction_date < :until"
    ),
    "deposit_held": (
        "SELECT coalesce(-sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.agreement_id = :a "
        "AND lower(acc.name) = 'security deposits held' AND j.transaction_date < :until"
    ),
    "gl_balance": (
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.entity_id = :p "
        "AND lower(acc.name) = lower(:n) AND j.transaction_date < :until"
    ),
}


def compare(engine: Engine, run_id: uuid.UUID) -> TieOut:
    """Compare every figure to the platform as of the run's date, record the results and
    fix the run. A figure with no mapping, or a lease with a balance Rent Manager does not
    show, is an exception and the run does not tie."""
    with engine.begin() as conn:
        run = (
            conn.execute(text("SELECT * FROM parallel.run WHERE id = :r"), {"r": run_id})
            .mappings()
            .one()
        )
        until = run["as_of"] + timedelta(days=1)
        figures = conn.execute(
            text(
                "SELECT f.kind, f.external_key, f.label, f.amount, m.agreement_id, "
                "m.ledger_account_name FROM parallel.external_figure f "
                "LEFT JOIN parallel.key_map m ON m.property_id = :p "
                "AND m.source_system = :sys AND m.external_key = f.external_key "
                "AND m.kind = CASE f.kind WHEN 'gl_balance' THEN 'gl_account' ELSE 'tenant' END "
                "WHERE f.run_id = :r ORDER BY f.kind, f.external_key"
            ),
            {"r": run_id, "p": run["property_id"], "sys": run["source_system"]},
        ).mappings()
        results = []
        seen_tenant_kinds: dict[str, set] = {}
        for f in figures:
            mapped = f["agreement_id"] or f["ledger_account_name"]
            platform = None
            if mapped:
                platform = Decimal(
                    conn.execute(
                        text(_PLATFORM[f["kind"]]),
                        {
                            "a": f["agreement_id"],
                            "p": run["property_id"],
                            "n": f["ledger_account_name"],
                            "until": until,
                        },
                    ).scalar_one()
                )
            if f["agreement_id"]:
                seen_tenant_kinds.setdefault(f["kind"], set()).add(f["agreement_id"])
            diff = (platform if platform is not None else Decimal(0)) - f["amount"]
            results.append(
                {
                    "kind": f["kind"],
                    "external_key": f["external_key"],
                    "label": f["label"],
                    "agreement_id": f["agreement_id"],
                    "ledger_account_name": f["ledger_account_name"],
                    "external_amount": f["amount"],
                    "platform_amount": platform,
                    "difference": diff if mapped else -f["amount"],
                    "finding": "unmapped" if not mapped else ("tied" if diff == 0 else "differs"),
                }
            )
        # A lease the platform holds a balance on that Rent Manager's report leaves out.
        for kind, seen in seen_tenant_kinds.items():
            others = conn.execute(
                text(
                    "SELECT a.id, a.reference FROM agreement.agreement a "
                    "WHERE a.property_id = :p AND NOT (a.id = ANY (:seen))"
                ),
                {"p": run["property_id"], "seen": list(seen)},
            ).all()
            for a in others:
                amount = Decimal(
                    conn.execute(text(_PLATFORM[kind]), {"a": a.id, "until": until}).scalar_one()
                )
                if amount != 0:
                    results.append(
                        {
                            "kind": kind,
                            "external_key": f"platform:{a.reference}",
                            "label": a.reference,
                            "agreement_id": a.id,
                            "ledger_account_name": None,
                            "external_amount": None,
                            "platform_amount": amount,
                            "difference": amount,
                            "finding": "only_in_platform",
                        }
                    )
        # An account the platform carries a balance in that the trial balance leaves out.
        gl_names = {
            (r["ledger_account_name"] or "").lower() for r in results if r["kind"] == "gl_balance"
        }
        if any(r["kind"] == "gl_balance" for r in results):
            balances = conn.execute(
                text(
                    "SELECT acc.name, sum(j.signed_amount) AS amount FROM ledger.journal_line j "
                    "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.entity_id = :p "
                    "AND j.transaction_date < :until GROUP BY acc.name "
                    "HAVING sum(j.signed_amount) <> 0 ORDER BY acc.name"
                ),
                {"p": run["property_id"], "until": until},
            ).all()
            for b in balances:
                if b.name.lower() not in gl_names:
                    results.append(
                        {
                            "kind": "gl_balance",
                            "external_key": f"platform:{b.name}",
                            "label": b.name,
                            "agreement_id": None,
                            "ledger_account_name": b.name,
                            "external_amount": None,
                            "platform_amount": Decimal(b.amount),
                            "difference": Decimal(b.amount),
                            "finding": "only_in_platform",
                        }
                    )
        for r in results:
            conn.execute(
                text(
                    "INSERT INTO parallel.result (run_id, kind, external_key, label, "
                    "agreement_id, ledger_account_name, external_amount, platform_amount, "
                    "difference, finding) VALUES (:run, :kind, :external_key, :label, "
                    ":agreement_id, :ledger_account_name, :external_amount, :platform_amount, "
                    ":difference, :finding)"
                ),
                {"run": run_id, **r},
            )
        tied_lines = sum(1 for r in results if r["finding"] == "tied")
        tied = bool(results) and tied_lines == len(results)
        net = sum((r["difference"] for r in results), Decimal(0))
        conn.execute(
            text(
                "UPDATE parallel.run SET compared_at = clock_timestamp(), tied = :t, "
                "lines = :n, lines_tied = :nt, net_difference = :net WHERE id = :r"
            ),
            {"r": run_id, "t": tied, "n": len(results), "nt": tied_lines, "net": net},
        )
    return TieOut(
        run_id,
        tied,
        len(results),
        tied_lines,
        net,
        [r for r in results if r["finding"] != "tied"],
    )


def cutover_ready(engine_or_session, property_id: uuid.UUID) -> bool:
    """True only when the last two month-end runs are consecutive months and both tie."""
    bind = engine_or_session
    if isinstance(bind, Engine):
        with bind.connect() as c:
            return c.execute(
                text("SELECT parallel.cutover_ready(:p)"), {"p": property_id}
            ).scalar_one()
    return bind.execute(text("SELECT parallel.cutover_ready(:p)"), {"p": property_id}).scalar_one()
