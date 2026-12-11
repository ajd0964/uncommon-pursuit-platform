"""Review pass PR A (decision 0025): Call, Text and Email beside each other on the household
header, and eviction status recorded step by step and shown on the household, the households
list and the open balance. Synthetic communities only."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.core import dial
from upp.web.demo import PASSWORD, build

DB = "upp_test_household_reach"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, **demo}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def rows(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).all()


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def household_with(world, *, sms: bool, matter: bool = False) -> uuid.UUID:
    """The first active household whose first lessee does or does not hold a mobile number."""
    found = rows(
        world,
        "SELECT a.id, bool_or(cp.channel = 'sms') AS sms, "
        "EXISTS (SELECT 1 FROM agreement.legal_matter m WHERE m.agreement_id = a.id) AS m "
        "FROM agreement.agreement a JOIN agreement.agreement_party ap ON ap.agreement_id = a.id "
        "AND ap.role = 'lessee' JOIN identity.contact_point cp ON cp.party_id = ap.party_id "
        "AND cp.retired_at IS NULL "
        "WHERE a.status = 'active' GROUP BY a.id ORDER BY a.id",
    )
    return next(r.id for r in found if r.sms == sms and r.m == matter)


def test_dial_targets_are_digits_with_country_code():
    assert dial("(313) 555-0142") == "+13135550142"
    assert dial("+1 313 555 0142") == "13135550142"


def test_call_text_and_email_sit_together_on_the_header(world):
    c = client(world)
    a = household_with(world, sms=True)
    page = c.get(f"/team/residents/{a}").text
    header = page.split('<nav class="rtabs"')[0]
    assert re.search(r'href="/team/calls/dial\?to=\+1313555\d{4}"[^>]*>Call<', header)
    # Text stays inside the platform (decision 0078): the Text page, addressed by number.
    assert re.search(r'href="/team/texts\?phone=\+1313555\d{4}"[^>]*>Text<', header)
    assert 'href="/team/inbox/new?to=' in header or "No email on file" in header


def test_a_landline_only_household_cannot_be_texted(world):
    c = client(world)
    a = household_with(world, sms=True)
    with world["plain"].begin() as x:  # the household's mobile numbers retired
        x.execute(
            text(
                "UPDATE identity.contact_point SET retired_at = clock_timestamp() "
                "WHERE channel = 'sms' AND party_id IN (SELECT party_id FROM "
                "agreement.agreement_party WHERE agreement_id = :a)"
            ),
            {"a": a},
        )
    header = c.get(f"/team/residents/{a}").text.split('<nav class="rtabs"')[0]
    assert 'href="/team/calls/dial?to=' in header
    assert 'href="/team/texts?phone=' not in header
    assert "No mobile number on file" in header


def test_the_demo_eviction_shows_on_household_list_and_open_balance(world):
    c = client(world)
    a = q(world, "SELECT agreement_id FROM agreement.legal_matter WHERE closed_at IS NULL")
    page = c.get(f"/team/residents/{a}").text
    assert "Eviction · Hearing set" in page
    assert "DEMO-26-0001-LT" in page and "Complaint filed" in page and "upcoming" in page
    assert "Eviction · Hearing set" in c.get("/team/residents").text
    assert 'class="pill urgent">Eviction<' in c.get("/team/balances").text


def test_a_notice_opens_a_matter_and_steps_follow_in_order(world):
    c = client(world)
    a = household_with(world, sms=True)
    url = f"/team/residents/{a}"
    tz = q(
        world,
        "SELECT pp.time_zone FROM inventory.property_profile pp JOIN agreement.agreement a "
        "ON a.property_id = pp.entity_id WHERE a.id = :a",
        a=a,
    )
    today = datetime.now(ZoneInfo(tz)).date()  # the community's day, as the console uses
    t = csrf(c, url)
    r = c.post(
        f"{url}/legal/open",
        data={
            "csrf": t,
            "reason": "nonpayment",
            "on_date": (today + timedelta(days=2)).isoformat(),
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_future")
    r = c.post(
        f"{url}/legal/open",
        data={
            "csrf": t,
            "reason": "nonpayment",
            "on_date": (today - timedelta(days=9)).isoformat(),
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_opened")
    assert "Eviction · Notice served" in c.get(url).text
    # A second notice while one is open is refused.
    r = c.post(
        f"{url}/legal/open",
        data={"csrf": t, "reason": "other", "on_date": today.isoformat()},
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_exists")
    # A step dated before the notice is refused; a complaint today is recorded.
    r = c.post(
        f"{url}/legal/step",
        data={
            "csrf": t,
            "stage": "complaint_filed",
            "on_date": (today - timedelta(days=20)).isoformat(),
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_order")
    r = c.post(
        f"{url}/legal/step",
        data={
            "csrf": t,
            "stage": "complaint_filed",
            "on_date": today.isoformat(),
            "case_number": "TEST-1",
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_step")
    assert "Eviction · Complaint filed" in c.get(url).text
    # Closing clears the status and keeps the docket.
    r = c.post(
        f"{url}/legal/close",
        data={"csrf": t, "outcome": "paid_and_dismissed"},
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=legal_closed")
    page = c.get(url).text
    assert "Eviction · " not in page.split('<nav class="rtabs"')[0]
    assert "Paid and dismissed" in page and "TEST-1" in page
    assert (
        q(
            world,
            "SELECT count(*) FROM agreement.legal_step s JOIN agreement.legal_matter m "
            "ON m.id = s.matter_id WHERE m.agreement_id = :a",
            a=a,
        )
        == 2
    )


def test_closed_matters_and_steps_cannot_be_changed(world):
    m = q(world, "SELECT id FROM agreement.legal_matter WHERE closed_at IS NOT NULL LIMIT 1")
    for sql in (
        "UPDATE agreement.legal_matter SET case_number = 'X' WHERE id = :m",
        "UPDATE agreement.legal_step SET note = 'x' WHERE matter_id = :m",
        "INSERT INTO agreement.legal_step (matter_id, stage, on_date) "
        "VALUES (:m, 'judgment', current_date)",
        "DELETE FROM agreement.legal_matter WHERE id = :m",
    ):
        with world["plain"].connect() as c, pytest.raises(DBAPIError):
            c.execute(text(sql), {"m": m})
