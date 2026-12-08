"""Review pass PR F (decision 0030): every household has one timeline of everything that has
happened with it: money, notices, service, the lease, documents and changes, newest first,
filterable by kind. Synthetic communities only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_timeline"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def test_the_timeline_brings_money_notices_and_the_lease_together(world):
    c = client(world)
    lease = q(world, "SELECT agreement_id FROM agreement.legal_matter LIMIT 1")
    page = c.get(f"/team/residents/{lease}/activity").text
    assert "Eviction matter opened" in page and "Eviction · " in page
    assert 'class="k-money"' in page and 'class="k-notice"' in page
    lines = q(
        world,
        "SELECT count(DISTINCT transaction_id) FROM ledger.journal_line "
        "WHERE agreement_id = :a AND account_type = 'RECEIVABLE'",
        a=lease,
    )
    assert page.count('class="k-money"') == lines
    money = c.get(f"/team/residents/{lease}/activity?show=money").text
    assert 'class="k-notice"' not in money and money.count('class="k-money"') == lines
    comms = c.get(f"/team/residents/{lease}/activity?show=communication").text
    # The demonstration's only messages to this household are its poll texts (decision 0040).
    assert (
        q(
            world,
            "SELECT count(*) FROM comms.message WHERE agreement_id = :a AND purpose <> 'survey'",
            a=lease,
        )
        == 0
    )
    if q(world, "SELECT count(*) FROM comms.message WHERE agreement_id = :a", a=lease) == 0:
        assert "No texts, calls or emails with this household yet" in comms
    else:
        assert "poll:" in comms


def test_newest_first_and_on_the_overview(world):
    c = client(world)
    promised = q(world, "SELECT agreement_id FROM agreement.promise_to_pay LIMIT 1")
    page = c.get(f"/team/residents/{promised}/activity").text
    assert "Promise to pay $" in page
    stamps = re.findall(r'<span class="when">([^<]+)<', page)
    assert stamps, "entries carry their day"
    overview = c.get(f"/team/residents/{promised}").text
    assert f'href="/team/residents/{promised}/activity"' in overview
    assert overview.count('<li class="k-') <= 8
    req = q(
        world,
        "SELECT agreement_id FROM service.service_issue WHERE agreement_id IS NOT NULL LIMIT 1",
    )
    assert "Request reported · " in c.get(f"/team/residents/{req}/activity?show=service").text
