"""What the close proposes and a person decides (decision 0060; AI register A25 and A27).

Two kinds of proposal sit on a close task, and neither changes the books or the
reconciliation until a named person accepts it:

- **Bank matches (A25).** For every bank line the bank's own matching left unmatched, the
  close looks for the postings that clear it, by rules a person can read: one posting of the
  same amount within the window, nearest date first; then every posting of one day adding to
  the line; then two or three postings in the window adding to it exactly. The matching is
  computed and stands without AI. Where A25 is switched on for the entity, AI also writes a
  short explanation for the reviewer of why the postings clear the line and what to check.
  Accepting records the match as the person's (`rule = manual`) and recomputes the
  reconciliation; the person still completes the reconciliation.
- **Variance explanations (A27).** For every line the flux agent flagged and no person has
  explained, AI drafts the explanation from the month's postings on that account. The
  person uses it as written, edits it, or discards it; a used draft becomes the person's
  explanation (`close.flux_note`) with the AI action named.

Every AI call goes through `upp.ai.service.draft`: the switch, the protected-trait filter,
the pseudonymizer (the names of the parties on the postings are replaced before anything
leaves the platform), the Register check, the fair housing wording guard (surface `report`)
and the chained action ledger."""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from upp.ai import service as ai
from upp.ai.gateway import Engine as AIEngine
from upp.banking.reconcile import complete_reconciliation as complete_rec
from upp.banking.reconcile import match as bank_match
from upp.banking.reconcile import reconcile as recompute
from upp.close import service as close
from upp.close.procedure import month_end, year_end
from upp.db import set_context

WINDOW_BEFORE = 10  # days a posting may precede its bank line (deposits clear late)
WINDOW_AFTER = 5  # days a posting may follow it (a check recorded after it cleared)
NEAREST = 20  # postings looked at for a combination of two or three
CANON = "D06 v64 §06 (every variance explained); D16 §11 (accurate, no surprises); D16 §03"
SYSTEM = (
    "You prepare month-end close workpapers for the controller of a residential real "
    "estate company, who will read, change or discard your words before they are used. "
    "Write plain, precise accounting sentences in the first person plural, with no filler "
    "and no exclamation marks. Use only the figures and postings given; where the cause is "
    "not shown by them, say what the controller should confirm rather than guess. Never "
    "state that anything is approved, correct or complete. People are shown as tokens such "
    "as [PERSON 1]; keep each token exactly as written. Return only the text."
)


@dataclass(frozen=True)
class Match:
    transaction_ids: list[int]
    reason: str
    postings: list[dict]


def _money(v) -> str:
    v = Decimal(v)
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _days(d: int) -> str:
    if d == 0:
        return "the same day"
    return f"{abs(d)} day{'s' if abs(d) != 1 else ''} {'before' if d < 0 else 'after'} it"


def _run_task(conn: Connection, task_id) -> tuple[dict, dict]:
    t = conn.execute(text("SELECT * FROM close.task WHERE id = :t"), {"t": task_id}).first()
    if t is None:
        raise close.Refused("No such task.")
    r = close.run(conn, t.run_id)
    if r["state"] == "certified":
        raise close.Refused("The close is certified.")
    if t.state in ("signed_off", "not_applicable"):
        raise close.Refused("This task is signed off.")
    return dict(t._mapping), r


def _end(r: dict) -> date:
    return month_end(r["month"]) if r["kind"] == "month" else year_end(r["month"])


# Reading -------------------------------------------------------------------------------------


def proposals(conn: Connection, task_id) -> list[dict]:
    """Every proposal on a task with its decision and its AI words, oldest first."""
    rows = conn.execute(
        text(
            "SELECT p.*, d.decision, d.at AS decided_at, d.note AS decision_note, "
            "concat_ws(' ', dp.given_name, dp.family_name) AS decided_by, "
            "x.output_text AS ai_text, x.status AS ai_status, x.register_findings, "
            "x.engine, x.model, rv.final_text AS ai_final, bl.posted_on, bl.amount, "
            "bl.description, ba.name AS bank_account, ba.account_last4 "
            "FROM close.proposal p "
            "LEFT JOIN close.proposal_decision d ON d.proposal_id = p.id "
            "LEFT JOIN identity.party dp ON dp.id = d.by_party "
            "LEFT JOIN ai.action x ON x.id = p.ai_action_id "
            "LEFT JOIN ai.review rv ON rv.action_id = p.ai_action_id "
            "LEFT JOIN ledger.bank_line bl ON bl.id = p.bank_line_id "
            "LEFT JOIN ledger.bank_account ba ON ba.id = bl.bank_account_id "
            "WHERE p.task_id = :t ORDER BY p.created_at, p.id"
        ),
        {"t": task_id},
    )
    out = []
    for r in rows:
        m = dict(r._mapping)
        if m["transaction_ids"]:
            m["postings"] = _postings(conn, m["bank_line_id"], list(m["transaction_ids"]))
        out.append(m)
    return out


def reconciliations(conn: Connection, entity_id, end: date) -> list[dict]:
    """Each bank account's statement covering the period end, with its reconciliation."""
    return [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT DISTINCT ON (a.id) a.id AS bank_account_id, a.name, a.account_last4, "
                "st.id AS statement_id, upper(st.period) - 1 AS through, r.difference, "
                "r.unmatched_bank_lines, r.completed_at, r.completed_by "
                "FROM ledger.bank_account a JOIN ledger.bank_statement st "
                "ON st.bank_account_id = a.id AND st.period @> CAST(:end AS date) "
                "LEFT JOIN ledger.reconciliation r ON r.statement_id = st.id "
                "WHERE a.entity_id = :e ORDER BY a.id, upper(st.period) DESC"
            ),
            {"e": entity_id, "end": end},
        )
    ]


def _postings(conn: Connection, bank_line_id, tx_ids: list[int]) -> list[dict]:
    return [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT b.transaction_id, b.posted_on, b.amount, t.narration, "
                "t.transaction_no FROM ledger.bank_book_line b "
                "JOIN ledger.bank_line l ON l.bank_account_id = b.bank_account_id "
                "JOIN ledger.transaction t ON t.id = b.transaction_id "
                "WHERE l.id = :l AND b.transaction_id = ANY(:tx) ORDER BY b.posted_on, "
                "b.transaction_id"
            ),
            {"l": bank_line_id, "tx": tx_ids},
        )
    ]


# Bank matches (A25) --------------------------------------------------------------------------


def find_match(line: dict, open_lines: list[dict]) -> Match | None:
    """The postings that clear one bank line, by the rules in the module text. `open_lines`
    are the account's unmatched postings in the window (posted_on, amount, transaction_id,
    narration). Returns None where no rule finds one."""
    amount, on = Decimal(line["amount"]), line["posted_on"]
    same_sign = [p for p in open_lines if (Decimal(p["amount"]) > 0) == (amount > 0)]
    by_near = sorted(
        same_sign, key=lambda p: (abs((p["posted_on"] - on).days), p["transaction_id"])
    )
    for p in by_near:
        if Decimal(p["amount"]) == amount:
            return Match(
                [p["transaction_id"]],
                f"One posting of the same amount, {_money(amount)}, recorded "
                f"{_days((p['posted_on'] - on).days)}.",
                [p],
            )
    by_day: dict[date, list[dict]] = {}
    for p in same_sign:
        by_day.setdefault(p["posted_on"], []).append(p)
    for day in sorted(by_day, key=lambda d: abs((d - on).days)):
        group = by_day[day]
        if len(group) > 1 and sum(Decimal(p["amount"]) for p in group) == amount:
            return Match(
                sorted(p["transaction_id"] for p in group),
                f"All {len(group)} postings of {day:%B %-d} add to {_money(amount)}, recorded "
                f"{_days((day - on).days)}.",
                group,
            )
    near = by_near[:NEAREST]
    for k in (2, 3):
        for combo in itertools.combinations(near, k):
            if sum(Decimal(p["amount"]) for p in combo) == amount:
                span = [(p["posted_on"] - on).days for p in combo]
                return Match(
                    sorted(p["transaction_id"] for p in combo),
                    f"{k} postings recorded between {_days(min(span))} and {_days(max(span))} "
                    f"add to {_money(amount)} exactly.",
                    list(combo),
                )
    return None


def _ai_on(conn: Connection, feature: str, entity_id) -> bool:
    return bool(
        conn.execute(text("SELECT ai.is_on(:f, :p)"), {"f": feature, "p": entity_id}).scalar()
    )


def _names(conn: Connection, tx_ids: list[int]) -> list[str]:
    """The names of the parties on these postings, for the pseudonymizer."""
    rows = conn.execute(
        text(
            "SELECT DISTINCT p.given_name, p.family_name, p.organization_name "
            "FROM ledger.posting_context c JOIN identity.party p ON p.id = c.party_id "
            "WHERE c.transaction_id = ANY(:tx)"
        ),
        {"tx": tx_ids},
    )
    out: list[str] = []
    for r in rows:
        full = " ".join(x for x in (r.given_name, r.family_name) if x)
        out += [x for x in (full, r.given_name, r.family_name, r.organization_name) if x]
    return out


def _draft(
    session: Session,
    feature: str,
    entity_id,
    request: str,
    context: dict,
    names,
    subject,
    ai_engine: AIEngine | None,
):
    try:
        return ai.draft(
            session,
            feature,
            entity_id,
            request,
            context=context,
            names=names,
            subject=subject,
            canon_section=CANON,
            system_text=SYSTEM,
            engine=ai_engine,
            surface="report",
        )
    except (ai.AIOff, ai.AIRefused) as e:
        raise close.Refused(str(e)) from e


def propose_matches(engine: Engine, task_id, *, by_party, ai_engine: AIEngine | None = None) -> int:
    """Propose the postings for every unmatched bank line on the statements covering the
    period end that has no proposal waiting. Returns how many were proposed."""
    with Session(bind=engine) as session, session.begin():
        conn = session.connection()
        set_context(conn, actor=close._actor(by_party))
        t, r = _run_task(conn, task_id)
        if t["agent"] != "bank":
            raise close.Refused("Only the bank reconciliation task takes match proposals.")
        end = _end(r)
        with_ai = _ai_on(conn, "A25", r["entity_id"])
        lines = conn.execute(
            text(
                "SELECT l.id, l.statement_id, l.bank_account_id, l.posted_on, l.amount, "
                "l.description "
                "FROM ledger.bank_line l JOIN ledger.bank_statement st ON st.id = l.statement_id "
                "JOIN ledger.bank_account a ON a.id = l.bank_account_id "
                "WHERE a.entity_id = :e AND st.period @> CAST(:end AS date) "
                "AND NOT EXISTS (SELECT 1 FROM ledger.bank_match m WHERE m.bank_line_id = l.id) "
                "AND NOT EXISTS (SELECT 1 FROM close.proposal p LEFT JOIN "
                "close.proposal_decision d ON d.proposal_id = p.id WHERE p.bank_line_id = l.id "
                "AND d.id IS NULL) ORDER BY l.posted_on, l.bank_reference"
            ),
            {"e": r["entity_id"], "end": end},
        ).all()
        taken: set[int] = {
            tx
            for (txs,) in conn.execute(
                text(
                    "SELECT p.transaction_ids FROM close.proposal p JOIN close.task t "
                    "ON t.id = p.task_id WHERE t.run_id = :r AND p.kind = 'match' "
                    "AND NOT EXISTS (SELECT 1 FROM close.proposal_decision d "
                    "WHERE d.proposal_id = p.id)"
                ),
                {"r": r["id"]},
            )
            for tx in txs
        }
        made = 0
        statements = set()
        for ln in lines:
            open_lines = [
                dict(x._mapping)
                for x in conn.execute(
                    text(
                        "SELECT b.transaction_id, b.posted_on, b.amount, t.narration "
                        "FROM ledger.bank_book_line b JOIN ledger.transaction t "
                        "ON t.id = b.transaction_id WHERE b.bank_account_id = :b "
                        "AND b.posted_on BETWEEN :lo AND :hi AND NOT EXISTS (SELECT 1 FROM "
                        "ledger.bank_match m WHERE m.bank_account_id = b.bank_account_id "
                        "AND m.transaction_id = b.transaction_id)"
                    ),
                    {
                        "b": ln.bank_account_id,
                        "lo": ln.posted_on - timedelta(days=WINDOW_BEFORE),
                        "hi": ln.posted_on + timedelta(days=WINDOW_AFTER),
                    },
                )
                if x.transaction_id not in taken
            ]
            statements.add(ln.statement_id)
            m = find_match(dict(ln._mapping), open_lines)
            if m is None:
                continue
            action = None
            if with_ai:
                d = _draft(
                    session,
                    "A25",
                    r["entity_id"],
                    "In two or three sentences for the controller, explain why these postings "
                    "clear this bank line, and name anything to confirm before accepting.",
                    {
                        "bank_line": {
                            "date": ln.posted_on,
                            "amount": str(ln.amount),
                            "description": ln.description,
                        },
                        "postings": [
                            {
                                "date": p["posted_on"],
                                "amount": str(p["amount"]),
                                "narration": p["narration"],
                            }
                            for p in m.postings
                        ],
                        "rule": m.reason,
                    },
                    _names(conn, m.transaction_ids),
                    ("bank_line", ln.id),
                    ai_engine,
                )
                action = d.action_id if d.status == "drafted" else None
            conn.execute(
                text(
                    "INSERT INTO close.proposal (task_id, kind, bank_line_id, transaction_ids, "
                    "reason, ai_action_id) VALUES (:t, 'match', :l, :tx, :why, :ai)"
                ),
                {"t": task_id, "l": ln.id, "tx": m.transaction_ids, "why": m.reason, "ai": action},
            )
            taken.update(m.transaction_ids)
            made += 1
    # The reconciliation's figures as they stand, so the reviewer sees the difference left.
    for statement in statements:
        recompute(engine, statement)
    return made


def _proposal(conn: Connection, proposal_id) -> dict:
    p = conn.execute(
        text(
            "SELECT p.*, d.id AS decided FROM close.proposal p LEFT JOIN close.proposal_decision "
            "d ON d.proposal_id = p.id WHERE p.id = :p"
        ),
        {"p": proposal_id},
    ).first()
    if p is None:
        raise close.Refused("No such proposal.")
    if p.decided:
        raise close.Refused("That proposal is already decided.")
    return dict(p._mapping)


def _review_ai(session: Session, p: dict, decision: str, final_text: str | None, note: str | None):
    """Close the AI draft's review in the same transaction as the person's decision."""
    if p["ai_action_id"] is None:
        return
    pending = session.execute(
        text(
            "SELECT 1 FROM ai.action x WHERE x.id = :a AND x.status = 'drafted' "
            "AND NOT EXISTS (SELECT 1 FROM ai.review r WHERE r.action_id = x.id)"
        ),
        {"a": p["ai_action_id"]},
    ).first()
    if pending:
        try:
            ai.review(session, p["ai_action_id"], decision, final_text, note)
        except ai.AIRefused as e:
            raise close.Refused(str(e)) from e


def _decide(conn: Connection, proposal_id, decision: str, by_party, note: str | None) -> None:
    conn.execute(
        text(
            "INSERT INTO close.proposal_decision (proposal_id, decision, by_party, note) "
            "VALUES (:p, :d, :by, :n)"
        ),
        {"p": proposal_id, "d": decision, "by": by_party, "n": (note or "").strip() or None},
    )


def accept_match(engine: Engine, proposal_id, *, by_party, note: str | None = None) -> None:
    """The person accepts the match: the bank line clears against the postings as the
    person's match, and the reconciliation is recomputed."""

    def go():
        with Session(bind=engine) as session, session.begin():
            conn = session.connection()
            set_context(conn, actor=close._actor(by_party))
            p = _proposal(conn, proposal_id)
            if p["kind"] != "match":
                raise close.Refused("That proposal is not a match.")
            _run_task(conn, p["task_id"])
            _review_ai(session, p, "approved", None, note)
            bank_match(conn, p["bank_line_id"], list(p["transaction_ids"]), "manual")
            _decide(conn, proposal_id, "accepted", by_party, note)
            return conn.execute(
                text("SELECT statement_id FROM ledger.bank_line WHERE id = :l"),
                {"l": p["bank_line_id"]},
            ).scalar_one()

    statement = close._db(go)
    recompute(engine, statement)


def discard(engine: Engine, proposal_id, *, by_party, note: str | None = None) -> None:
    """The person discards a proposal of either kind; nothing changes but the record."""

    def go():
        with Session(bind=engine) as session, session.begin():
            conn = session.connection()
            set_context(conn, actor=close._actor(by_party))
            p = _proposal(conn, proposal_id)
            _run_task(conn, p["task_id"])
            _review_ai(session, p, "discarded", None, note)
            _decide(conn, proposal_id, "discarded", by_party, note)

    close._db(go)


def complete_reconciliation(engine: Engine, task_id, statement_id, *, by_party) -> None:
    """A person completes a tied reconciliation; the database refuses unless it ties."""
    with engine.connect() as conn:
        t, r = _run_task(conn, task_id)
        if t["agent"] != "bank":
            raise close.Refused("Only the bank reconciliation task completes a reconciliation.")
        ok = conn.execute(
            text(
                "SELECT 1 FROM ledger.bank_statement st JOIN ledger.bank_account a "
                "ON a.id = st.bank_account_id WHERE st.id = :s AND a.entity_id = :e"
            ),
            {"s": statement_id, "e": r["entity_id"]},
        ).first()
    if not ok:
        raise close.Refused("No such statement for this entity.")
    rec = recompute(engine, statement_id)
    if not rec.tied:
        raise close.Refused(
            f"The reconciliation does not tie yet: difference {_money(rec.difference)}, "
            f"{rec.unmatched_bank_lines} bank line(s) unmatched."
        )
    close._db(lambda: complete_rec(engine, statement_id, by=close._actor(by_party)))


# Variance explanations (A27) -----------------------------------------------------------------


def _account_context(conn: Connection, entity_id, account_id: int, start: date, end: date):
    acct = conn.execute(
        text("SELECT account_code, name FROM ledger.account WHERE id = :a"), {"a": account_id}
    ).first()
    by_source = [
        {"source": r.subledger or "general", "postings": r.n, "total": str(r.total)}
        for r in conn.execute(
            text(
                "SELECT subledger::text AS subledger, count(*) AS n, sum(signed_amount) AS total "
                "FROM ledger.journal_line WHERE entity_id = :e AND account_id = :a "
                "AND transaction_date >= :s AND transaction_date < :d GROUP BY 1 ORDER BY 3"
            ),
            {"e": entity_id, "a": account_id, "s": start, "d": end + timedelta(days=1)},
        )
    ]
    largest = [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT j.transaction_id, j.transaction_date::date AS date, j.signed_amount AS "
                "amount, t.narration FROM ledger.journal_line j JOIN ledger.transaction t "
                "ON t.id = j.transaction_id WHERE j.entity_id = :e AND j.account_id = :a "
                "AND j.transaction_date >= :s AND j.transaction_date < :d "
                "ORDER BY abs(j.signed_amount) DESC, j.transaction_id LIMIT 8"
            ),
            {"e": entity_id, "a": account_id, "s": start, "d": end + timedelta(days=1)},
        )
    ]
    return acct, by_source, largest


def draft_explanations(
    engine: Engine, task_id, *, by_party, ai_engine: AIEngine | None = None
) -> int:
    """AI drafts the explanation of every flagged line with no explanation and no draft
    waiting. Refused where A27 is switched off for the entity. Returns how many drafted."""
    with Session(bind=engine) as session, session.begin():
        conn = session.connection()
        set_context(conn, actor=close._actor(by_party))
        t, r = _run_task(conn, task_id)
        if t["agent"] not in ("flux", "annual_flux"):
            raise close.Refused("Only a flux task takes drafted explanations.")
        if t["workpaper_id"] is None:
            raise close.Refused("The agent prepares the task first.")
        if not _ai_on(conn, "A27", r["entity_id"]):
            raise close.Refused(
                "Variance and close commentary (AI) is switched off for this entity. Only the "
                "Principal switches it on, in AI Controls."
            )
        wp = conn.execute(
            text("SELECT figures, exceptions FROM close.workpaper WHERE id = :w"),
            {"w": t["workpaper_id"]},
        ).first()
        explained = set(close.flux_notes(conn, task_id))
        waiting = {
            a
            for (a,) in conn.execute(
                text(
                    "SELECT p.account_id FROM close.proposal p WHERE p.task_id = :t "
                    "AND p.kind = 'explanation' AND NOT EXISTS (SELECT 1 FROM "
                    "close.proposal_decision d WHERE d.proposal_id = p.id)"
                ),
                {"t": task_id},
            )
        }
        lines = {str(x["account_id"]): x for x in (wp.figures or {}).get("lines", [])}
        start, end = r["month"], _end(r)
        made = 0
        for x in wp.exceptions or []:
            if x.get("kind") != "variance":
                continue
            account = int(x["ref"])
            if account in explained or account in waiting:
                continue
            acct, by_source, largest = _account_context(conn, r["entity_id"], account, start, end)
            line = lines.get(str(account), {})
            d = _draft(
                session,
                "A27",
                r["entity_id"],
                "In two or three sentences, explain why this line moved, from the postings "
                "given, and what is being done or should be confirmed.",
                {
                    "account": f"{acct.account_code} {acct.name}" if acct else str(account),
                    "period": f"{start:%B %Y}" if r["kind"] == "month" else f"fiscal {start:%Y}",
                    "this_period": line.get("current"),
                    "compared_with": line.get("against"),
                    "flagged_because": x["what"],
                    "by_source": by_source,
                    "largest_postings": [
                        {"date": p["date"], "amount": str(p["amount"]), "narration": p["narration"]}
                        for p in largest
                    ],
                },
                _names(conn, [p["transaction_id"] for p in largest]),
                ("close_task", uuid.UUID(str(task_id))),
                ai_engine,
            )
            if d.status != "drafted":
                continue
            conn.execute(
                text(
                    "INSERT INTO close.proposal (task_id, kind, account_id, reason, ai_action_id) "
                    "VALUES (:t, 'explanation', :a, :why, :ai)"
                ),
                {"t": task_id, "a": account, "why": x["what"], "ai": d.action_id},
            )
            made += 1
    return made


def use_explanation(
    engine: Engine, proposal_id, *, by_party, final_text: str | None = None
) -> None:
    """The person uses the AI draft as written, or with their edits; it becomes the
    person's explanation of the line, with the AI action named."""

    def go():
        with Session(bind=engine) as session, session.begin():
            conn = session.connection()
            set_context(conn, actor=close._actor(by_party))
            p = _proposal(conn, proposal_id)
            if p["kind"] != "explanation":
                raise close.Refused("That proposal is not an explanation.")
            _run_task(conn, p["task_id"])
            original = conn.execute(
                text("SELECT output_text FROM ai.action WHERE id = :a"), {"a": p["ai_action_id"]}
            ).scalar()
            words = (final_text or "").strip() or original
            decision = "approved" if words == original else "edited"
            _review_ai(session, p, decision, words, None)
            conn.execute(
                text(
                    "INSERT INTO close.flux_note (task_id, account_id, explanation, by_party, "
                    "ai_action_id) VALUES (:t, :a, :x, :p, :ai)"
                ),
                {
                    "t": p["task_id"],
                    "a": p["account_id"],
                    "x": words,
                    "p": by_party,
                    "ai": p["ai_action_id"],
                },
            )
            _decide(conn, proposal_id, "accepted", by_party, None)

    close._db(go)


def close_path(conn: Connection, subject_kind: str | None, subject_id) -> str | None:
    """Where a close AI draft is decided, for the AI review queue: the close run's page at
    the task, or None for a subject that is not the close's."""
    if subject_kind == "close_task":
        sql = "SELECT t.run_id, t.code FROM close.task t WHERE t.id = :s"
    elif subject_kind == "bank_line":
        sql = (
            "SELECT t.run_id, t.code FROM close.proposal p JOIN close.task t ON t.id = p.task_id "
            "WHERE p.bank_line_id = :s ORDER BY p.created_at DESC LIMIT 1"
        )
    else:
        return None
    row = conn.execute(text(sql), {"s": subject_id}).first()
    return f"/team/close/{row.run_id}#task-{row.code}" if row else None


def summary(rows: list[dict]) -> dict:
    """Counts for the task header: waiting, accepted, discarded."""
    out = {"waiting": 0, "accepted": 0, "discarded": 0}
    for p in rows:
        out[p["decision"] or "waiting"] += 1
    return out


__all__ = [
    "Match",
    "accept_match",
    "close_path",
    "complete_reconciliation",
    "discard",
    "draft_explanations",
    "find_match",
    "proposals",
    "propose_matches",
    "reconciliations",
    "summary",
    "use_explanation",
]
