"""Month-End Close in the console (decision 0057): the controller opens a close, the agents
prepare, the controller soft closes, signs off, posts an adjustment and certifies; the
property manager sees it and cannot act; the trial balance rolls prior years' income and
expense into retained earnings. Synthetic community."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from python_accounting.transactions import JournalEntry
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import guard_for
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_webclose"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    with plain.connect() as c:
        prop = c.execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1")).scalar()
    yield {"app": create_app(plain, ledger), "plain": plain, "ledger": ledger, "prop": prop}
    plain.dispose()
    ledger.dispose()


def signed_in(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def q(world, sql, **p):
    with world["plain"].connect() as c:
        return c.execute(text(sql), p).scalar()


def test_guards():
    assert guard_for("/team/close", "GET") == ("acct.close", "V")
    assert guard_for("/team/close/x/certify", "POST") == ("acct.close", "AE")


def test_controller_closes_a_month_in_the_console(world):
    c = signed_in(world, CONTROLLER)
    home = c.get("/team/close")
    assert (
        home.status_code == 200 and "Month-End Close" in home.text and "Open A Close" in home.text
    )
    token = csrf(home.text)
    r = c.post(
        "/team/close",
        data={"csrf": token, "entity_id": str(world["prop"]), "kind": "month", "month": "2026-11"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "close_opened" in r.headers["location"]
    url = r.headers["location"].split("?")[0]
    run_id = url.rsplit("/", 1)[1]

    page = c.get(url).text
    assert "M01 · Invoices And Receipts Cut Off" in page and "Run The Agents" in page
    c.post(f"{url}/prepare", data={"csrf": token})
    page = c.get(url).text
    assert "Ready For Review" in page and "Bank Reconciliation Agent" in page
    # A task is acted on only through its own close (QA 2026-12-09).
    for step in ("prepare", "sign-off", "return", "not-applicable"):
        r = c.post(
            f"{url}/{step}",
            data={"csrf": token, "task_id": str(uuid.uuid4()), "note": "x"},
            follow_redirects=False,
        )
        assert r.status_code == 422 and "not part of this close" in r.text, step
    # The page's words are the platform's own; a link cannot put words in an alert (W1-17).
    assert "Wire the funds now" not in c.get(url + "?problem=Wire%20the%20funds%20now").text
    c.post(f"{url}/soft-close", data={"csrf": token})
    assert q(world, "SELECT close.month_state(:e, '2026-11-01')", e=world["prop"]) == "soft_closed"

    r = c.post(
        f"{url}/adjust",
        data={
            "csrf": token,
            "debit": "Utilities",
            "credit": "Vendor payables",
            "amount": "310.00",
            "narration": "November water bill accrued",
        },
        follow_redirects=False,
    )
    assert "close_adjusted" in r.headers["location"]

    # Sign off every agent task through the console.
    with world["ledger"].connect() as conn:
        tasks = conn.execute(
            text(
                "SELECT t.id, t.agent, w.ties, w.exceptions FROM close.task t "
                "LEFT JOIN close.workpaper w ON w.id = t.workpaper_id "
                "WHERE t.run_id = :r AND t.agent IS NOT NULL ORDER BY t.seq"
            ),
            {"r": run_id},
        ).all()
    c.post(f"{url}/prepare", data={"csrf": token})  # again, after the adjustment
    with world["ledger"].connect() as conn:
        tasks = conn.execute(
            text(
                "SELECT t.id, t.agent, w.ties, w.exceptions FROM close.task t "
                "LEFT JOIN close.workpaper w ON w.id = t.workpaper_id "
                "WHERE t.run_id = :r AND t.agent IS NOT NULL ORDER BY t.seq"
            ),
            {"r": run_id},
        ).all()
    for t in tasks:
        if t.agent == "flux":
            for x in t.exceptions:
                c.post(
                    f"{url}/explain",
                    data={
                        "csrf": token,
                        "task_id": str(t.id),
                        "account_id": x["ref"],
                        "explanation": "Conversion balances carried in.",
                    },
                )
        r = c.post(
            f"{url}/sign-off",
            data={
                "csrf": token,
                "task_id": str(t.id),
                "note": "" if t.ties else "Known differences.",
            },
            follow_redirects=False,
        )
        assert "close_signed" in r.headers["location"], r.headers["location"]

    r = c.post(
        f"{url}/certify",
        data={"csrf": token, "note": "November is complete."},
        follow_redirects=False,
    )
    assert "close_certified" in r.headers["location"], r.headers["location"]
    assert q(world, "SELECT close.month_state(:e, '2026-11-01')", e=world["prop"]) == "locked"
    page = c.get(url).text
    assert "Certifications" in page and "Reopen" in page

    # The property manager sees the close and cannot act on it.
    pm = signed_in(world)
    assert pm.get(url).status_code == 200
    r = pm.post(f"{url}/reopen", data={"csrf": csrf(pm.get(url).text), "reason": "Try"})
    assert r.status_code == 403


def test_trial_balance_rolls_prior_years_into_retained_earnings(world):
    # A fee posted in 2026 and another in 2027: in January 2027 the expense account shows
    # only 2027, and 2026's income and expense sit in retained earnings.
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["prop"])
        t = draft(
            s,
            JournalEntry,
            books["Operating bank"],
            [(books["Bank service charges"], Decimal("55.00"))],
            narration="Bank fee",
            when=datetime.combine(date(2027, 1, 5), time(12)),
            credited=True,
        )
        record_context(s, t.id, "general", property_id=world["prop"])
        t.post(s)
    c = signed_in(world, CONTROLLER)
    page = c.get("/team/ledger?month=2027-01").text
    assert "Retained earnings (prior years)" in page
    row = re.search(r"Bank service charges</a></td>.*?</tr>", page, re.S | re.I).group(0)
    assert "$55.00" in row
    tb = c.get("/team/reports?r=trial-balance&month=2027-01")
    assert tb.status_code == 200 and "Retained earnings (prior years)" in tb.text
    assert "Debits equal credits." in tb.text
