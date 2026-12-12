"""The close, end to end (decision 0057): open a run, let the agents prepare, a person signs
off each task, posts any close adjustment, explains each flagged variance, certifies, and
the period locks. Reopening is a person's act with a reason.

Every write takes the ledger engine (the database owner role the services use) and names
the person acting; the database refuses a sign-off, certification, lock or reopening that
does not name a person, and a reviewer who prepared the task."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from upp.close import agents, procedure
from upp.close.procedure import MONTH, YEAR, business_day, month_end, year_end
from upp.db import set_context
from upp.governance import file_document
from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, record_context, use_books

STATE_WORDS = {
    "open": "Open",
    "prepared": "Ready For Review",
    "returned": "Returned",
    "signed_off": "Signed Off",
    "not_applicable": "Not Applicable",
}
PERIOD_WORDS = {"open": "Open", "soft_closed": "Soft Closed", "locked": "Locked"}


class Refused(ValueError):
    """A close step the procedure does not allow, in words a person can act on."""


def _actor(party) -> str | None:
    return f"party:{party}" if party else None


def _db(fn):
    """Database refusals (the procedure's lines held in the database) as Refused."""
    try:
        return fn()
    except DBAPIError as e:
        msg = str(getattr(e.orig, "diag", None) and e.orig.diag.message_primary or e.orig)
        raise Refused(msg[:1].upper() + msg[1:]) from e


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _first(month: date) -> date:
    return month.replace(day=1)


# Reading ------------------------------------------------------------------------------------


def run(conn: Connection, run_id) -> dict:
    r = conn.execute(
        text(
            "SELECT r.*, e.display_name AS entity, close.month_state(r.entity_id, r.month) AS "
            "period_state FROM close.run r JOIN entity.entity e ON e.id = r.entity_id "
            "WHERE r.id = :r"
        ),
        {"r": run_id},
    ).first()
    if r is None:
        raise Refused("No such close.")
    return dict(r._mapping)


def tasks(conn: Connection, run_id) -> list[dict]:
    return [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT t.*, w.summary, w.ties, w.difference, w.figures, w.exceptions, "
                "w.digest, w.created_at AS prepared_on, "
                "concat_ws(' ', rv.given_name, rv.family_name) AS reviewer, "
                "concat_ws(' ', pp.given_name, pp.family_name) AS preparer_person "
                "FROM close.task t LEFT JOIN close.workpaper w ON w.id = t.workpaper_id "
                "LEFT JOIN identity.party rv ON rv.id = t.reviewed_by_party "
                "LEFT JOIN identity.party pp ON pp.id = t.prepared_by_party "
                "WHERE t.run_id = :r ORDER BY t.seq"
            ),
            {"r": run_id},
        )
    ]


def certifications(conn: Connection, run_id) -> list[dict]:
    return [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT c.*, concat_ws(' ', p.given_name, p.family_name) AS who "
                "FROM close.certification c JOIN identity.party p ON p.id = c.by_party "
                "WHERE c.run_id = :r ORDER BY c.at"
            ),
            {"r": run_id},
        )
    ]


def flux_notes(conn: Connection, task_id) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for r in conn.execute(
        text(
            "SELECT n.*, concat_ws(' ', p.given_name, p.family_name) AS who FROM close.flux_note n "
            "JOIN identity.party p ON p.id = n.by_party WHERE n.task_id = :t ORDER BY n.at"
        ),
        {"t": task_id},
    ):
        out[r.account_id] = dict(r._mapping)  # the latest explanation stands
    return out


def overview(conn: Connection, entities: list) -> list[dict]:
    """Every entity's runs, newest first, with progress."""
    return [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT r.id, r.entity_id, e.display_name AS entity, r.kind, r.month, r.state, "
                "close.month_state(r.entity_id, r.month) AS period_state, "
                "count(t.id) AS tasks, count(t.id) FILTER (WHERE t.state IN "
                "('signed_off', 'not_applicable')) AS done, count(t.id) FILTER "
                "(WHERE t.state = 'prepared') AS waiting, count(t.id) FILTER "
                "(WHERE t.state = 'prepared' AND NOT coalesce(w.ties, true)) AS exceptions, "
                "min(t.due_on) FILTER (WHERE t.state NOT IN ('signed_off', 'not_applicable')) "
                "AS next_due FROM close.run r JOIN entity.entity e ON e.id = r.entity_id "
                "LEFT JOIN close.task t ON t.run_id = r.id LEFT JOIN close.workpaper w "
                "ON w.id = t.workpaper_id WHERE r.entity_id = ANY(:e) "
                "GROUP BY r.id, e.display_name ORDER BY r.month DESC, r.kind, e.display_name"
            ),
            {"e": list(entities)},
        )
    ]


def periods(conn: Connection, entity, months: int = 13, today: date | None = None) -> list[dict]:
    """The entity's last `months` months and the state of each."""
    today = today or date.today()
    out, m = [], _first(today)
    for _ in range(months):
        out.append(m)
        m = (m - timedelta(days=1)).replace(day=1)
    rows = {
        r.month: r.state
        for r in conn.execute(
            text("SELECT month, state FROM close.period WHERE entity_id = :e"), {"e": entity}
        )
    }
    return [{"month": m, "state": rows.get(m, "open")} for m in out]


# Opening and preparing ------------------------------------------------------------------------


def open_run(engine: Engine, entity_id, kind: str, month: date, *, actor: str | None = None):
    """Open the close of a month, or of a fiscal year (`month` = its first month), with its
    tasks from the procedure. Opening twice returns the run already open."""
    if kind not in ("month", "year"):
        raise Refused("A close is for a month or a year.")
    month = _first(month)
    steps = MONTH if kind == "month" else YEAR
    end = month_end(month) if kind == "month" else year_end(month)
    with engine.begin() as conn:
        set_context(conn, actor=actor)
        if kind == "year":
            fy = agents.fiscal_year_start(conn, entity_id, month)
            if fy != month:
                raise Refused(f"The fiscal year starts {fy:%B %Y}.")
        existing = conn.execute(
            text("SELECT id FROM close.run WHERE entity_id = :e AND kind = :k AND month = :m"),
            {"e": entity_id, "k": kind, "m": month},
        ).scalar()
        if existing:
            return existing
        run_id = conn.execute(
            text(
                "INSERT INTO close.run (entity_id, kind, month, procedure_version) "
                "VALUES (:e, :k, :m, :v) RETURNING id"
            ),
            {"e": entity_id, "k": kind, "m": month, "v": procedure.VERSION},
        ).scalar_one()
        for n, step in enumerate(steps, start=1):
            conn.execute(
                text(
                    "INSERT INTO close.task (run_id, code, seq, phase, title, agent, due_on) "
                    "VALUES (:r, :c, :n, :p, :t, :a, :d)"
                ),
                {
                    "r": run_id,
                    "c": step.code,
                    "n": n,
                    "p": step.phase,
                    "t": step.title,
                    "a": step.agent,
                    "d": business_day(end, step.business_day),
                },
            )
    return run_id


def _scope(r: dict) -> agents.Scope:
    end = month_end(r["month"]) if r["kind"] == "month" else year_end(r["month"])
    return agents.Scope(r["entity_id"], r["month"], end)


def prepare(engine: Engine, task_id, *, actor: str | None = None) -> uuid.UUID:
    """Run the task's agent and keep its workpaper. The task is then ready for review."""
    with engine.begin() as conn:
        set_context(conn, actor=actor)
        t = conn.execute(
            text("SELECT * FROM close.task WHERE id = :t FOR UPDATE"), {"t": task_id}
        ).first()
        if t is None:
            raise Refused("No such task.")
        if t.agent is None:
            raise Refused("A person does this task; no agent prepares it.")
        if t.state in ("signed_off", "not_applicable"):
            raise Refused("This task is signed off.")
        r = run(conn, t.run_id)
        if r["state"] == "certified":
            raise Refused("The close is certified.")
        name, fn = agents.AGENTS[t.agent]
        paper = fn(conn, _scope(r))
        body = {
            "task": t.code,
            "agent": t.agent,
            "version": agents.VERSION,
            "summary": paper.summary,
            "ties": paper.ties,
            "difference": paper.difference,
            "figures": paper.figures,
            "exceptions": paper.exceptions,
        }
        wp = conn.execute(
            text(
                "INSERT INTO close.workpaper (task_id, prepared_by_agent, agent_version, summary, "
                "figures, exceptions, difference, ties, digest) VALUES (:t, :a, :v, :s, "
                "CAST(:f AS jsonb), CAST(:x AS jsonb), :d, :ties, :g) RETURNING id"
            ),
            {
                "t": task_id,
                "a": t.agent,
                "v": agents.VERSION,
                "s": paper.summary,
                "f": json.dumps(paper.figures, default=str),
                "x": json.dumps(paper.exceptions, default=str),
                "d": paper.difference,
                "ties": paper.ties,
                "g": _digest(body),
            },
        ).scalar_one()
        conn.execute(
            text(
                "UPDATE close.task SET state = 'prepared', prepared_by_agent = :a, "
                "prepared_by_party = NULL, prepared_at = clock_timestamp(), workpaper_id = :w, "
                "review_note = NULL WHERE id = :t"
            ),
            {"a": t.agent, "w": wp, "t": task_id},
        )
    return wp


def prepare_all(engine: Engine, run_id, *, actor: str | None = None) -> int:
    """Every agent task not yet signed off, in procedure order. Returns how many ran."""
    with engine.connect() as conn:
        waiting = [
            r.id
            for r in conn.execute(
                text(
                    "SELECT id FROM close.task WHERE run_id = :r AND agent IS NOT NULL "
                    "AND state IN ('open', 'prepared', 'returned') ORDER BY seq"
                ),
                {"r": run_id},
            )
        ]
    for task_id in waiting:
        prepare(engine, task_id, actor=actor)
    return len(waiting)


# A person's acts -------------------------------------------------------------------------------


def _task(conn: Connection, task_id) -> dict:
    t = conn.execute(
        text("SELECT * FROM close.task WHERE id = :t FOR UPDATE"), {"t": task_id}
    ).first()
    if t is None:
        raise Refused("No such task.")
    return dict(t._mapping)


def sign_off(engine: Engine, task_id, *, by_party, note: str | None = None) -> None:
    """A person signs off a prepared task. A workpaper with exceptions is signed off only
    with a note saying how each is resolved; a flux task, only once every flagged line has
    its explanation (D06 §06)."""

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            t = _task(conn, task_id)
            if t["agent"] is None:
                raise Refused("This task is done by the act itself, not signed off.")
            if t["state"] != "prepared":
                raise Refused("Only a task ready for review is signed off.")
            wp = conn.execute(
                text("SELECT ties, exceptions FROM close.workpaper WHERE id = :w"),
                {"w": t["workpaper_id"]},
            ).first()
            if t["agent"] in ("flux", "annual_flux"):
                notes = flux_notes(conn, task_id)
                missing = [x["what"] for x in wp.exceptions if int(x["ref"]) not in notes]
                if missing:
                    raise Refused(
                        f"{len(missing)} variance(s) still need their explanation: "
                        + "; ".join(missing[:3])
                    )
            elif not wp.ties and not (note or "").strip():
                raise Refused(
                    "The workpaper has exceptions: say how each is resolved before signing off."
                )
            conn.execute(
                text(
                    "UPDATE close.task SET state = 'signed_off', reviewed_by_party = :p, "
                    "reviewed_at = clock_timestamp(), review_note = :n WHERE id = :t"
                ),
                {"p": by_party, "n": (note or "").strip() or None, "t": task_id},
            )

    _db(go)


def return_task(engine: Engine, task_id, *, by_party, note: str) -> None:
    """A person sends a prepared task back with what is wrong; the agent prepares it again
    once the books are put right."""
    if not (note or "").strip():
        raise Refused("Say what is wrong, so it can be put right.")

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            t = _task(conn, task_id)
            if t["state"] != "prepared":
                raise Refused("Only a task ready for review is returned.")
            conn.execute(
                text("UPDATE close.task SET state = 'returned', review_note = :n WHERE id = :t"),
                {"n": note.strip(), "t": task_id},
            )

    _db(go)


def not_applicable(engine: Engine, task_id, *, by_party, reason: str) -> None:
    if not (reason or "").strip():
        raise Refused("Say why the task does not apply this period.")

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            t = _task(conn, task_id)
            if t["state"] in ("signed_off", "not_applicable"):
                raise Refused("This task is already done.")
            if t["agent"] is None:
                raise Refused("A person's act is never marked not applicable.")
            conn.execute(
                text(
                    "UPDATE close.task SET state = 'not_applicable', reviewed_by_party = :p, "
                    "reviewed_at = clock_timestamp(), review_note = :n WHERE id = :t"
                ),
                {"p": by_party, "n": reason.strip(), "t": task_id},
            )

    _db(go)


def explain(
    engine: Engine, task_id, account_id: int, *, by_party, explanation: str, ai_action_id=None
) -> None:
    """A person's explanation of one flagged variance (it may start from an AI draft the
    person approved or edited, named by its action)."""

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            t = _task(conn, task_id)
            if t["agent"] not in ("flux", "annual_flux"):
                raise Refused("Only a flux task carries explanations.")
            if t["state"] in ("signed_off", "not_applicable"):
                raise Refused("This task is signed off.")
            conn.execute(
                text(
                    "INSERT INTO close.flux_note (task_id, account_id, explanation, by_party, "
                    "ai_action_id) VALUES (:t, :a, :x, :p, :ai)"
                ),
                {
                    "t": task_id,
                    "a": account_id,
                    "x": (explanation or "").strip(),
                    "p": by_party,
                    "ai": ai_action_id,
                },
            )

    _db(go)


def soft_close(engine: Engine, run_id, *, by_party, reason: str = "Month-end close") -> None:
    """A person soft closes the month: the subledgers stop and only close adjustments post.
    Completes task M02."""

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            r = run(conn, run_id)
            if r["kind"] != "month":
                raise Refused("A year closes by certifying it.")
            conn.execute(
                text("SELECT close.soft_close(:e, :m, :p, :w)"),
                {"e": r["entity_id"], "m": r["month"], "p": by_party, "w": reason},
            )
            conn.execute(
                text(
                    "UPDATE close.task SET state = 'signed_off', reviewed_by_party = :p, "
                    "reviewed_at = clock_timestamp(), review_note = :w "
                    "WHERE run_id = :r AND code = 'M02'"
                ),
                {"p": by_party, "w": reason, "r": run_id},
            )

    _db(go)


def post_adjustment(
    engine: Engine,
    run_id,
    *,
    by_party,
    debit: str,
    credit: str,
    amount: Decimal,
    narration: str,
    reverses: bool = False,
) -> int:
    """A person posts a close adjustment into the soft-closed month, dated its last day.
    Agents never post (ruling held for Ara's veto). An accrual (`reverses`), such as a
    month's utilities consumed and not yet billed, posts with its reversal on the first day
    of the next month, so the invoice that follows is entered as usual and the expense
    lands once, in the month it was incurred (decision 0083)."""
    amount = Decimal(amount).quantize(Decimal("0.01"))
    if amount <= 0:
        raise Refused("An adjustment is a positive amount.")
    if not (narration or "").strip():
        raise Refused("Say what the adjustment is for.")
    if debit == credit:
        raise Refused("Debit and credit are different accounts.")

    def go():
        with unit_of_work(engine) as s:
            conn = s.connection()
            set_context(conn, actor=_actor(by_party))
            r = run(conn, run_id)
            if r["kind"] != "month":
                raise Refused("Adjustments post to a month.")
            if r["period_state"] != "soft_closed":
                raise Refused(
                    "Soft close the month first; adjustments post to a soft-closed month."
                )
            books = use_books(s, r["entity_id"])
            for label in (debit, credit):
                if label not in books.accounts:
                    ensure_account(s, books, label)
            when = datetime.combine(month_end(r["month"]), time(23, 0))
            t = draft(
                s,
                JournalEntry,
                books[credit],
                [(books[debit], amount)],
                narration=narration.strip(),
                when=when,
                credited=True,
            )
            record_context(s, t.id, "close_adjustment", property_id=r["entity_id"])
            t.post(s)
            back = None
            if reverses:
                nxt = month_end(r["month"]) + timedelta(days=1)
                rt = draft(
                    s,
                    JournalEntry,
                    books[debit],
                    [(books[credit], amount)],
                    narration=f"Reversal: {narration.strip()}",
                    when=datetime.combine(nxt, time(0, 30)),
                    credited=True,
                )
                record_context(s, rt.id, "close_adjustment", property_id=r["entity_id"])
                rt.post(s)
                back = rt.id
            conn.execute(
                text(
                    "INSERT INTO close.adjustment (entity_id, month, transaction_id, narration, "
                    "posted_by_party, reversal_transaction_id) VALUES (:e, :m, :t, :n, :p, :rv)"
                ),
                {
                    "e": r["entity_id"],
                    "m": r["month"],
                    "t": t.id,
                    "n": narration.strip(),
                    "p": by_party,
                    "rv": back,
                },
            )
            return t.id

    return _db(go)


def set_credit_allowance(engine: Engine, run_id, *, by_party, allowance, basis: str) -> int | None:
    """A person sets the month's allowance for credit losses on receivables that are not
    lease income (ASC 326-20-30-1), with its basis. The change posts into the soft-closed
    month as a close adjustment, dated its last day (decision 0084)."""
    from upp.receivables.collectibility import Refused as CollectRefused
    from upp.receivables.collectibility import record_allowance

    try:
        amount = Decimal(str(allowance)).quantize(Decimal("0.01"))
    except (ArithmeticError, ValueError) as e:
        raise Refused("Give the allowance as an amount.") from e

    def go():
        with unit_of_work(engine) as s:
            conn = s.connection()
            set_context(conn, actor=_actor(by_party))
            r = run(conn, run_id)
            if r["kind"] != "month":
                raise Refused("The allowance is set for a month.")
            if r["period_state"] != "soft_closed":
                raise Refused(
                    "Soft close the month first; the allowance posts to a soft-closed month."
                )
            end = month_end(r["month"])
            try:
                txn = record_allowance(
                    s,
                    r["entity_id"],
                    as_of=end,
                    allowance=amount,
                    basis=basis,
                    by_party=by_party,
                    when=datetime.combine(end, time(23, 0)),
                    subledger="close_adjustment",
                )
            except CollectRefused as e:
                raise Refused(str(e)) from e
            if txn is not None:
                conn.execute(
                    text(
                        "INSERT INTO close.adjustment (entity_id, month, transaction_id, "
                        "narration, posted_by_party) VALUES (:e, :m, :t, :n, :p)"
                    ),
                    {
                        "e": r["entity_id"],
                        "m": r["month"],
                        "t": txn,
                        "n": f"Allowance for credit losses set to {amount:,.2f}",
                        "p": by_party,
                    },
                )
            return txn

    return _db(go)


def _package_bytes(conn: Connection, r: dict, ts: list[dict]) -> bytes:
    sc = _scope(r)
    body = {
        "entity": r["entity"],
        "entity_id": str(r["entity_id"]),
        "close": r["kind"],
        "period": [str(sc.start), str(sc.end)],
        "procedure_version": r["procedure_version"],
        "statements": agents.statements(conn, r["entity_id"], sc.start, sc.end),
        "tasks": [
            {
                "code": t["code"],
                "title": t["title"],
                "state": t["state"],
                "prepared_by": t["prepared_by_agent"] or t["preparer_person"],
                "reviewed_by": t["reviewer"],
                "reviewed_at": t["reviewed_at"],
                "note": t["review_note"],
                "workpaper_digest": t["digest"],
                "summary": t["summary"],
            }
            for t in ts
        ],
    }
    return json.dumps(body, indent=1, sort_keys=True, default=str).encode()


def certify(engine: Engine, run_id, *, by_party, note: str, is_principal: bool = False) -> str:
    """A person certifies the close. A month locks; a year (the Principal's act, ruling held
    for Ara's veto) closes the fiscal year in the ledger. The package is filed under the
    entity's shortcode as a financial statement (D17 §14: kept permanently) and its digest
    and the ledger chain's head are kept with the certification."""

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            r = run(conn, run_id)
            if r["kind"] == "year" and not is_principal:
                raise Refused("The Principal certifies the year-end close.")
            ts = tasks(conn, run_id)
            content = _package_bytes(conn, r, ts)
            sc = _scope(r)
            label = f"{sc.start:%B %Y}" if r["kind"] == "month" else f"fiscal year {sc.start.year}"
            doc = file_document(
                Session(bind=conn),
                r["entity_id"],
                title=f"Close package, {label}",
                media_type="application/json",
                content=content,
                retention_class="financial_statement",
                links=[("close.run", run_id)],
                actor=_actor(by_party),
            )
            digest = hashlib.sha256(content).hexdigest()
            conn.execute(
                text("SELECT close.certify(:r, :p, :n, :d, :doc)"),
                {"r": run_id, "p": by_party, "n": note, "d": digest, "doc": doc},
            )
            return digest

    return _db(go)


def reopen_month(engine: Engine, entity_id, month: date, *, by_party, reason: str) -> None:
    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            conn.execute(
                text("SELECT close.reopen_month(:e, :m, :p, :w)"),
                {"e": entity_id, "m": _first(month), "p": by_party, "w": reason},
            )

    if not (reason or "").strip():
        raise Refused("Say why the month is reopened.")
    _db(go)


def reopen_year(engine: Engine, run_id, *, by_party, reason: str, is_principal: bool) -> None:
    if not is_principal:
        raise Refused("The Principal reopens a closed year.")
    if not (reason or "").strip():
        raise Refused("Say why the year is reopened.")

    def go():
        with engine.begin() as conn:
            set_context(conn, actor=_actor(by_party))
            conn.execute(
                text("SELECT close.reopen_year(:r, :p, :w)"),
                {"r": run_id, "p": by_party, "w": reason},
            )

    _db(go)


def closing_month(today: date) -> date:
    """The month whose close is now in progress: last month."""
    return (_first(today) - timedelta(days=1)).replace(day=1)
