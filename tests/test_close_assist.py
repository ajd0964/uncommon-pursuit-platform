"""Close proposals (decision 0060): the close proposes bank matches by readable rules (A25,
AI explains where switched on) and AI drafts variance explanations (A27); a named person
accepts, edits or discards each, and nothing changes the books or the reconciliation until
they do. Names on the postings never reach the model. Synthetic community."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

import pytest
from python_accounting.transactions import JournalEntry
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ai import service as ai
from upp.ai.gateway import Reply
from upp.banking.reconcile import BankFileLine, ParsedStatement, auto_match, import_statement
from upp.close import assist
from upp.close import service as close
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.web.demo import build

DB = "upp_test_close_assist"
NOV = date(2026, 11, 1)
D = Decimal


class Capture:
    name = "fixed"
    model = "claude-opus-5-5"

    def __init__(self, answer="Rent posted early for December accounts for most of the rise."):
        self.answer, self.sent = answer, []

    def complete(self, system, prompt):
        self.sent.append(prompt)
        return Reply(self.answer, self.model, 400, 60)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    with plain.begin() as c:
        prop = c.execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1")).scalar()
        ada, ben = (
            c.execute(
                text(
                    "INSERT INTO identity.party (kind, given_name, family_name, "
                    "registered_entity_id) VALUES ('person', :g, 'Ledger', :p) RETURNING id"
                ),
                {"g": g, "p": prop},
            ).scalar_one()
            for g in ("Ada", "Ben")
        )
        firm = c.execute(
            text(
                "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
                "VALUES ('organization', 'Close Robot Inc.', :p) RETURNING id"
            ),
            {"p": prop},
        ).scalar_one()
        bank = c.execute(
            text(
                "SELECT id FROM ledger.bank_account WHERE entity_id = :p AND purpose = 'operating'"
            ),
            {"p": prop},
        ).scalar_one()
    run_id = close.open_run(ledger, prop, "month", NOV)
    yield {
        "plain": plain,
        "ledger": ledger,
        "prop": prop,
        "ada": ada,
        "ben": ben,
        "firm": firm,
        "bank": bank,
        "run": run_id,
    }
    plain.dispose()
    ledger.dispose()


def task(world, code):
    with world["ledger"].connect() as c:
        return next(t for t in close.tasks(c, world["run"]) if t["code"] == code)


def receipt(world, day: date, amount: str) -> int:
    """A deposit into the operating account, as a receipt would post one."""
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["prop"])
        t = draft(
            s,
            JournalEntry,
            books["Operating bank"],
            [(books["Bank service charges"], D(amount))],
            narration=f"Deposit {amount}",
            when=datetime.combine(day, time(12)),
            credited=False,
        )
        record_context(s, t.id, "general", property_id=world["prop"])
        t.post(s)
        return t.id


def switch_on(world, feature):
    with Session(world["plain"]) as s:
        ai.set_switch(s, feature, world["prop"], "on", "close demonstration")
        s.commit()


def test_find_match_rules_in_order():
    line = {"posted_on": date(2026, 11, 17), "amount": D("500.00")}
    book = [
        {"transaction_id": 1, "posted_on": date(2026, 11, 9), "amount": D("500.00")},
        {"transaction_id": 2, "posted_on": date(2026, 11, 15), "amount": D("500.00")},
        {"transaction_id": 3, "posted_on": date(2026, 11, 16), "amount": D("-500.00")},
    ]
    m = assist.find_match(line, book)
    assert m.transaction_ids == [2] and "2 days before it" in m.reason  # nearest same sign
    day = [
        {"transaction_id": 4, "posted_on": date(2026, 11, 14), "amount": D("200.00")},
        {"transaction_id": 5, "posted_on": date(2026, 11, 14), "amount": D("300.00")},
    ]
    m = assist.find_match(line, day)
    assert m.transaction_ids == [4, 5] and "All 2 postings of November 14" in m.reason
    spread = [
        {"transaction_id": 6, "posted_on": date(2026, 11, 12), "amount": D("125.00")},
        {"transaction_id": 7, "posted_on": date(2026, 11, 13), "amount": D("75.00")},
        {"transaction_id": 8, "posted_on": date(2026, 11, 18), "amount": D("300.00")},
    ]
    m = assist.find_match(line, spread)
    assert m.transaction_ids == [6, 7, 8] and m.reason.startswith("3 postings")
    assert assist.find_match(line, spread[:2]) is None


def test_bank_matches_are_proposed_and_a_person_accepts_or_discards(world):
    L = world["ledger"]
    late = receipt(world, date(2026, 11, 10), "1234.57")
    a = receipt(world, date(2026, 11, 11), "222.22")
    b = receipt(world, date(2026, 11, 12), "333.33")
    exact = receipt(world, date(2026, 11, 12), "77.77")
    lines = [
        BankFileLine(date(2026, 11, 12), D("77.77"), "DEPOSIT", "B-1"),
        BankFileLine(date(2026, 11, 14), D("555.55"), "DEPOSIT", "B-2"),
        BankFileLine(date(2026, 11, 17), D("1234.57"), "REMOTE DEPOSIT", "B-3"),
        BankFileLine(date(2026, 11, 30), D("-12.00"), "SERVICE FEE", "B-4"),
    ]
    stmt = ParsedStatement(
        date(2026, 11, 1), date(2026, 11, 30), D("0"), sum(x.amount for x in lines), lines
    )
    with Session(L) as s:
        st = import_statement(s, world["bank"], stmt, file_content=b"x", file_name="nov.csv")
        s.commit()
    assert auto_match(L, st) == 1  # only the exact same-day deposit needs no judgment

    close.prepare(L, task(world, "M03")["id"])
    switch_on(world, "A25")
    eng = Capture("These postings clear the deposit; confirm the deposit slip.")
    made = assist.propose_matches(L, task(world, "M03")["id"], by_party=world["ada"], ai_engine=eng)
    assert made == 2  # the fee has no posting to propose
    with L.connect() as c:
        ps = {
            p["description"] + str(p["amount"]): p
            for p in assist.proposals(c, task(world, "M03")["id"])
        }
    combo, slow = ps["DEPOSIT555.55"], ps["REMOTE DEPOSIT1234.57"]
    assert sorted(combo["transaction_ids"]) == sorted([a, b])
    assert slow["transaction_ids"] == [late] and "7 days before it" in slow["reason"]
    assert slow["ai_text"].startswith("These postings") and slow["ai_status"] == "drafted"
    # Nothing is matched until a person accepts.
    assert assist.propose_matches(L, task(world, "M03")["id"], by_party=world["ada"]) == 0
    with L.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM ledger.bank_match WHERE transaction_id = ANY(:t)"),
                {"t": [late, a, b]},
            ).scalar()
            == 0
        )

    with pytest.raises(close.Refused, match="by a person"):
        assist.accept_match(L, slow["id"], by_party=world["firm"])
    assist.accept_match(L, slow["id"], by_party=world["ben"])
    assist.discard(L, combo["id"], by_party=world["ben"], note="Two separate deposits per slip.")
    with pytest.raises(close.Refused, match="already decided"):
        assist.accept_match(L, combo["id"], by_party=world["ben"])
    with L.connect() as c:
        m = c.execute(
            text("SELECT rule, matched_by FROM ledger.bank_match WHERE transaction_id = :t"),
            {"t": late},
        ).one()
        assert m.rule == "manual" and m.matched_by == f"party:{world['ben']}"
        rv = c.execute(
            text("SELECT decision, reviewed_by FROM ai.review WHERE action_id = :a"),
            {"a": slow["ai_action_id"]},
        ).one()
        assert rv.decision == "approved" and rv.reviewed_by == f"party:{world['ben']}"
        rec = c.execute(
            text("SELECT unmatched_bank_lines FROM ledger.reconciliation WHERE statement_id = :s"),
            {"s": st},
        ).scalar()
        assert rec == 2  # the discarded deposit and the fee
        # A discarded line is proposed again on the next run.
    assert assist.propose_matches(L, task(world, "M03")["id"], by_party=world["ada"]) == 1
    with pytest.raises(close.Refused, match="does not tie"):
        assist.complete_reconciliation(L, task(world, "M03")["id"], st, by_party=world["ben"])
    assert exact  # matched by the bank's own rule


def test_explanations_are_drafted_only_when_on_and_a_person_uses_or_discards_them(world):
    L = world["ledger"]
    close.prepare(L, task(world, "M10")["id"])
    t = task(world, "M10")
    flagged = [x for x in t["exceptions"] if x["kind"] == "variance"]
    assert flagged, "the demonstration month flags conversion balances"
    with pytest.raises(close.Refused, match="switched off"):
        assist.draft_explanations(L, t["id"], by_party=world["ada"])

    switch_on(world, "A27")
    eng = Capture()
    made = assist.draft_explanations(L, t["id"], by_party=world["ada"], ai_engine=eng)
    assert made == len(flagged)
    assert assist.draft_explanations(L, t["id"], by_party=world["ada"], ai_engine=eng) == 0
    # The names of the parties on the postings never leave the platform.
    with L.connect() as c:
        names = [
            r[0]
            for r in c.execute(
                text(
                    "SELECT DISTINCT p.family_name FROM ledger.journal_line j "
                    "JOIN identity.party p ON p.id = j.party_id WHERE j.entity_id = :e "
                    "AND p.kind = 'person' AND p.family_name IS NOT NULL "
                    "AND j.transaction_date >= '2026-11-01' AND j.transaction_date < '2026-12-01'"
                ),
                {"e": world["prop"]},
            )
        ]
        names = [n for n in names if len(n) > 3]
    for prompt in eng.sent:
        assert '"account"' in prompt and "largest_postings" in prompt
        for n in names:
            assert n not in prompt, n

    with L.connect() as c:
        ps = [p for p in assist.proposals(c, t["id"]) if p["kind"] == "explanation"]
    first = ps[0]
    with pytest.raises(close.Refused, match="by a person"):
        assist.use_explanation(L, first["id"], by_party=world["firm"])
    assist.use_explanation(
        L, first["id"], by_party=world["ben"], final_text="December rent posted in November."
    )
    if len(ps) > 1:
        assist.discard(L, ps[1]["id"], by_party=world["ben"])
    with L.connect() as c:
        note = close.flux_notes(c, t["id"])[first["account_id"]]
        assert note["explanation"] == "December rent posted in November."
        assert note["ai_action_id"] == first["ai_action_id"] and note["by_party"] == world["ben"]
        assert (
            c.execute(
                text("SELECT decision FROM ai.review WHERE action_id = :a"),
                {"a": first["ai_action_id"]},
            ).scalar()
            == "edited"
        )
        assert assist.summary(assist.proposals(c, t["id"]))["accepted"] >= 1
        assert assist.close_path(c, "close_task", t["id"]) == (
            f"/team/close/{world['run']}#task-M10"
        )
        assert assist.close_path(c, "household", t["id"]) is None
