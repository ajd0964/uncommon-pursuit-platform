"""Month-end and year-end close (decision 0055): agents prepare, a person signs off and
certifies, and the database holds the lines (no agent sign-off, reviewer not the preparer,
soft close takes only close adjustments, a locked month takes nothing, a year closes only
when every month is locked, reopening needs a person and a reason). Synthetic community."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

import pytest
from python_accounting.transactions import JournalEntry
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.close import agents
from upp.close import service as close
from upp.close.procedure import MONTH, YEAR, business_day, year_opens_on
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.web.demo import build

DB = "upp_test_close"
NOV = date(2026, 11, 1)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    with plain.begin() as c:
        prop = c.execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1")).scalar()
        people = [
            c.execute(
                text(
                    "INSERT INTO identity.party (kind, given_name, family_name, "
                    "registered_entity_id) VALUES ('person', :g, 'Ledger', :p) RETURNING id"
                ),
                {"g": g, "p": prop},
            ).scalar_one()
            for g in ("Ada", "Ben")
        ]
        firm = c.execute(
            text(
                "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
                "VALUES ('organization', 'Close Robot Inc.', :p) RETURNING id"
            ),
            {"p": prop},
        ).scalar_one()
    yield {
        "plain": plain,
        "ledger": ledger,
        "prop": prop,
        "ada": people[0],
        "ben": people[1],
        "firm": firm,
    }
    plain.dispose()
    ledger.dispose()


def q(world, sql, **p):
    with world["ledger"].connect() as c:
        return c.execute(text(sql), p).scalar()


def post_general(world, day: date, amount="25.00", subledger="general"):
    """An ordinary posting, as any subledger would make one."""
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["prop"])
        t = draft(
            s,
            JournalEntry,
            books["Operating bank"],
            [(books["Bank service charges"], Decimal(amount))],
            narration="Bank fee",
            when=datetime.combine(day, time(12)),
            credited=True,
        )
        record_context(s, t.id, subledger, property_id=world["prop"])
        t.post(s)
        return t.id


def finish_tasks(world, run_id, by):
    """Sign off every prepared agent task, with a note where it has exceptions and an
    explanation for every flagged variance."""
    with world["ledger"].connect() as c:
        ts = close.tasks(c, run_id)
    for t in ts:
        if t["agent"] is None or t["state"] in ("signed_off", "not_applicable"):
            continue
        if t["agent"] in ("flux", "annual_flux"):
            for x in t["exceptions"]:
                close.explain(
                    world["ledger"],
                    t["id"],
                    int(x["ref"]),
                    by_party=by,
                    explanation="Opening balances carried in at conversion.",
                )
        close.sign_off(
            world["ledger"],
            t["id"],
            by_party=by,
            note=None if t["ties"] else "Known conversion differences, recorded.",
        )


def test_procedure_is_complete_and_dated():
    assert [s.code for s in MONTH] == [f"M{n:02d}" for n in range(1, 13)]
    assert [s.code for s in YEAR] == [f"Y{n:02d}" for n in range(1, 7)]
    assert all(s.agent in agents.AGENTS for s in MONTH + YEAR if s.agent)
    assert [s.code for s in MONTH if s.agent is None] == ["M02"]
    # November 30, 2026 is a Monday; business day 10 is Monday, December 14.
    assert business_day(date(2026, 11, 30), 10) == date(2026, 12, 14)
    # Week 9 of Q4 for a calendar fiscal year (D17 S-03).
    assert year_opens_on(date(2026, 1, 1)) == date(2026, 11, 26)


def test_a_month_closes_by_agents_and_people_and_then_locks(world):
    L = world["ledger"]
    run_id = close.open_run(L, world["prop"], "month", NOV)
    assert close.open_run(L, world["prop"], "month", NOV) == run_id  # opened once

    assert close.prepare_all(L, run_id) == 11  # every task but the soft close
    with L.connect() as c:
        ts = {t["code"]: t for t in close.tasks(c, run_id)}
    assert ts["M03"]["prepared_by_agent"] == "bank"
    assert ts["M11"]["ties"] is True  # in balance, chain verifies
    assert ts["M12"]["figures"]["debits"] == ts["M12"]["figures"]["credits"]
    for t in ts.values():
        if t["agent"]:
            assert len(t["digest"]) == 64 and t["state"] == "prepared"

    # Certifying now is refused: tasks are open and the month is not soft closed.
    with pytest.raises(close.Refused, match="not signed off"):
        close.certify(L, run_id, by_party=world["ada"], note="Too early")

    # Only a person signs off; an organization (or an agent, which has no party) cannot.
    with pytest.raises(close.Refused, match="person"):
        close.sign_off(L, ts["M11"]["id"], by_party=world["firm"])

    # A workpaper with exceptions needs a note saying how they are resolved.
    exc = next(
        (
            t
            for t in ts.values()
            if t["agent"] and not t["ties"] and t["agent"] not in ("flux", "annual_flux")
        ),
        None,
    )
    if exc:
        with pytest.raises(close.Refused, match="exceptions"):
            close.sign_off(L, exc["id"], by_party=world["ada"])

    # A returned task goes back to be prepared again.
    close.return_task(L, ts["M04"]["id"], by_party=world["ada"], note="Re-run after the import.")
    with L.connect() as c:
        assert close.tasks(c, run_id)[3]["state"] == "returned"
    close.prepare(L, ts["M04"]["id"])

    # Soft close: ordinary postings stop, a close adjustment by a person posts.
    close.soft_close(L, run_id, by_party=world["ada"])
    with pytest.raises(Exception, match="soft closed"):
        post_general(world, date(2026, 11, 20))
    post_general(world, date(2026, 12, 2))  # December is open
    tx = close.post_adjustment(
        L,
        run_id,
        by_party=world["ben"],
        debit="Bank service charges",
        credit="Operating bank",
        amount=Decimal("40.00"),
        narration="November bank fee accrued at close",
    )
    assert (
        q(world, "SELECT posted_by_party FROM close.adjustment WHERE transaction_id = :t", t=tx)
        == world["ben"]
    )

    close.prepare_all(L, run_id)  # re-run against the books as they now stand
    with L.connect() as c:
        m09 = next(t for t in close.tasks(c, run_id) if t["code"] == "M09")
    assert m09["figures"]["adjustments"][0]["by"] == "Ben Ledger"
    finish_tasks(world, run_id, world["ada"])

    digest = close.certify(L, run_id, by_party=world["ada"], note="November closed")
    assert len(digest) == 64
    assert q(world, "SELECT close.month_state(:e, :m)", e=world["prop"], m=NOV) == "locked"
    cert = q(
        world,
        "SELECT chain_digest FROM close.certification WHERE run_id = :r AND act = 'certified'",
        r=run_id,
    )
    assert cert and len(cert) == 64
    assert (
        q(
            world,
            "SELECT retention_class FROM governance.document d JOIN close.certification "
            "c ON c.package_document = d.id WHERE c.run_id = :r",
            r=run_id,
        )
        == "financial_statement"
    )

    # Nothing posts to a locked month, close adjustment or not; tasks are frozen.
    with pytest.raises(Exception, match="locked"):
        post_general(world, date(2026, 11, 10))
    with pytest.raises(Exception, match="locked"):
        post_general(world, date(2026, 11, 10), subledger="close_adjustment")
    with pytest.raises(close.Refused, match="signed off|certified"):
        close.prepare(L, ts["M03"]["id"])
    with pytest.raises(Exception, match="certified"), L.begin() as c:
        c.execute(
            text("UPDATE close.task SET state = 'open' WHERE id = :t"), {"t": ts["M03"]["id"]}
        )

    # Reopening needs a reason; it soft closes the month and sends agent tasks back.
    with pytest.raises(close.Refused, match="why"):
        close.reopen_month(L, world["prop"], NOV, by_party=world["ada"], reason=" ")
    close.reopen_month(L, world["prop"], NOV, by_party=world["ben"], reason="Late utility bill")
    assert q(world, "SELECT close.month_state(:e, :m)", e=world["prop"], m=NOV) == "soft_closed"
    with L.connect() as c:
        states = {t["code"]: t["state"] for t in close.tasks(c, run_id)}
    assert states["M02"] == "signed_off" and states["M03"] == "open"
    assert q(world, "SELECT count(*) FROM close.certification WHERE run_id = :r", r=run_id) == 2

    # And closes again.
    close.prepare_all(L, run_id)
    finish_tasks(world, run_id, world["ada"])
    close.certify(L, run_id, by_party=world["ben"], note="November closed again")
    assert q(world, "SELECT close.month_state(:e, :m)", e=world["prop"], m=NOV) == "locked"


def test_reviewer_is_never_the_preparer(world):
    L = world["ledger"]
    run_id = close.open_run(L, world["prop"], "month", date(2026, 9, 1))
    with L.begin() as c:
        tid = c.execute(
            text("SELECT id FROM close.task WHERE run_id = :r AND code = 'M03'"), {"r": run_id}
        ).scalar()
        c.execute(
            text(
                "UPDATE close.task SET state = 'prepared', prepared_by_party = :p, "
                "prepared_at = now() WHERE id = :t"
            ),
            {"p": world["ada"], "t": tid},
        )
    with pytest.raises(Exception, match="check"), L.begin() as c:
        c.execute(
            text("UPDATE close.task SET reviewed_by_party = :p, reviewed_at = now() WHERE id = :t"),
            {"p": world["ada"], "t": tid},
        )


def test_period_changes_are_a_persons_act_and_logged(world):
    with pytest.raises(Exception, match="person"), world["ledger"].begin() as c:
        c.execute(
            text("SELECT close.soft_close(:e, :m, :p, 'x')"),
            {"e": world["prop"], "m": date(2026, 8, 1), "p": world["firm"]},
        )
    with pytest.raises(Exception, match="append-only"), world["ledger"].begin() as c:
        c.execute(text("DELETE FROM close.period_event"))
    with pytest.raises(Exception, match="append-only"), world["ledger"].begin() as c:
        c.execute(text("UPDATE close.workpaper SET ties = true"))


def test_flux_needs_every_variance_explained(world):
    L = world["ledger"]
    run_id = close.open_run(L, world["prop"], "month", date(2026, 10, 1))
    with L.connect() as c:
        tid = next(t["id"] for t in close.tasks(c, run_id) if t["code"] == "M10")
    with L.begin() as c:
        c.execute(text("SELECT 1"))
    close.prepare(L, tid)
    with L.connect() as c:
        t = next(t for t in close.tasks(c, run_id) if t["code"] == "M10")
    if t["exceptions"]:
        with pytest.raises(close.Refused, match="explanation"):
            close.sign_off(L, tid, by_party=world["ada"])
        with pytest.raises(close.Refused):
            close.explain(
                L, tid, int(t["exceptions"][0]["ref"]), by_party=world["ada"], explanation="short"
            )
    for x in t["exceptions"]:
        close.explain(
            L,
            tid,
            int(x["ref"]),
            by_party=world["ada"],
            explanation="Conversion opening balances landed in this month.",
        )
    close.sign_off(L, tid, by_party=world["ada"])


def test_flux_threshold_needs_both_percent_and_dollars():
    assert agents._flagged(Decimal("12000"), Decimal("10000"))  # +$2,000, +20%
    assert not agents._flagged(Decimal("10500"), Decimal("10000"))  # $500
    assert not agents._flagged(Decimal("105000"), Decimal("100000"))  # $5,000 but 5%
    assert agents._flagged(Decimal("1500"), Decimal("0"))  # new line, $1,500


def test_year_end_needs_every_month_and_the_principal(world):
    L = world["ledger"]
    fy = date(2026, 1, 1)
    yr = close.open_run(L, world["prop"], "year", fy)
    with pytest.raises(close.Refused, match="fiscal year starts"):
        close.open_run(L, world["prop"], "year", date(2026, 3, 1))
    close.prepare_all(L, yr)
    with L.connect() as c:
        y01 = next(t for t in close.tasks(c, yr) if t["code"] == "Y01")
        y03 = next(t for t in close.tasks(c, yr) if t["code"] == "Y03")
    assert y01["ties"] is False  # months not yet locked
    assert y03["figures"]["threshold"] == "2000"

    # Close every month of 2026 (November is already locked).
    for m in range(1, 13):
        month = date(2026, m, 1)
        if q(world, "SELECT close.month_state(:e, :m)", e=world["prop"], m=month) == "locked":
            continue
        rid = close.open_run(L, world["prop"], "month", month)
        close.soft_close(L, rid, by_party=world["ada"])
        close.prepare_all(L, rid)
        finish_tasks(world, rid, world["ben"])
        close.certify(L, rid, by_party=world["ben"], note=f"{month:%B} closed")

    close.prepare_all(L, yr)
    finish_tasks(world, yr, world["ada"])
    with pytest.raises(close.Refused, match="Principal"):
        close.certify(L, yr, by_party=world["ada"], note="Year closed")
    close.certify(L, yr, by_party=world["ada"], note="Fiscal 2026 closed", is_principal=True)
    status = q(
        world,
        "SELECT rp.status::text FROM ledger.reporting_period rp JOIN "
        "ledger.entity_book b ON b.ledger_entity_id = rp.entity_id WHERE b.entity_id = :e "
        "AND rp.calendar_year = 2026",
        e=world["prop"],
    )
    assert status == "CLOSED"
    with pytest.raises(close.Refused, match="year"):
        close.reopen_month(
            L, world["prop"], date(2026, 12, 1), by_party=world["ada"], reason="Audit adjustment"
        )

    # The Principal reopens the year: December soft closes, journal entries only.
    with pytest.raises(close.Refused, match="Principal"):
        close.reopen_year(L, yr, by_party=world["ada"], reason="Audit", is_principal=False)
    close.reopen_year(L, yr, by_party=world["ada"], reason="Audit adjustments", is_principal=True)
    assert (
        q(world, "SELECT close.month_state(:e, :m)", e=world["prop"], m=date(2026, 12, 1))
        == "soft_closed"
    )
    dec = q(
        world,
        "SELECT id FROM close.run WHERE entity_id = :e AND kind = 'month' AND month = '2026-12-01'",
        e=world["prop"],
    )
    close.post_adjustment(
        L,
        dec,
        by_party=world["ben"],
        debit="Professional fees",
        credit="Operating bank",
        amount=Decimal("1200.00"),
        narration="Audit fee accrued per the auditors",
    )


def test_equity_rollforward_ties(world):
    with world["ledger"].connect() as c:
        paper = agents.equity(c, agents.Scope(world["prop"], date(2026, 1, 1), date(2026, 12, 31)))
    assert paper.ties, paper.summary
