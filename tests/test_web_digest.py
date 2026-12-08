"""Daily Resident Digest (decision 0042): written by the team for tomorrow, published once,
sent by each resident's choices, never changed after, and missed evenings shown.
Synthetic community only."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.digest.service import compose
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_digest"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    yield {
        "app": create_app(plain, ledger),
        "plain": plain,
        "prop": result["property"],
        "logins": [login for login, _ in result["logins"]],
        "people": [h.party_id for _, h in result["logins"]],
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def q(world, sql, **p):
    with Session(world["plain"]) as s:
        return s.execute(text(sql), p).all()


def test_compose_groups_by_category_and_honours_skips():
    entries = [
        {"category": "event", "body": "Lights walk at 6."},
        {"category": "move_in", "body": "We welcome the Ortega household."},
    ]
    body = compose("Demo Estates", date(2026, 12, 9), entries)
    assert body.startswith("Tomorrow at Demo Estates, Wednesday, December 9.")
    assert "Move-Ins\nWe welcome" in body and "Community Events\nLights walk" in body
    assert "Move-Ins" not in compose("D", date(2026, 12, 9), entries, skip={"move_in"})
    assert compose("D", date(2026, 12, 9), entries, skip={"move_in", "event"}) is None


def test_console_shows_draft_history_and_a_missed_evening(world):
    page = client(world).get("/team/digest").text
    assert '<h1 class="serif">Daily Digest</h1>' in page
    assert "Our winter lights walk" in page and ">Draft<" in page
    assert page.count('<span class="pill urgent">Missed</span>') == 1
    assert "Publish and send to" in page
    assert "What the Record Shows" in page


def test_resident_choices_shape_who_receives_what(world):
    me, other = world["logins"][2], world["logins"][3]
    c = client(world, me)
    page = c.get("/digest").text
    assert "<h1>Daily Digest</h1>" in page and "A hard frost" in page
    r = c.post(
        "/digest",
        data={"csrf": csrf(page), "frequency": "daily", "channel": "both", "keep": ["event"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    o = client(world, other)
    o.post("/digest", data={"csrf": csrf(o.get("/digest").text), "frequency": "off",
                            "channel": "email", "keep": ["event"]})  # fmt: skip
    t = client(world)
    page = t.get("/team/digest").text
    day = _tomorrow(world)
    sent = t.post(f"/team/digest/{day}/send", data={"csrf": csrf(page)},
                  follow_redirects=False)  # fmt: skip
    assert sent.status_code == 303
    mine = q(
        world,
        "SELECT d.channel, m.body FROM digest.delivery d JOIN comms.message m ON m.id = "
        "d.message_id JOIN digest.edition e ON e.id = d.edition_id WHERE d.party_id = :p "
        "AND e.for_day = :d",
        p=world["people"][2],
        d=day,
    )
    assert {r.channel for r in mine} == {"email", "sms"}
    assert all("winter lights walk" in r.body and "front entry gate" not in r.body for r in mine)
    assert not q(world, "SELECT 1 FROM digest.delivery d JOIN digest.edition e ON e.id = "
                 "d.edition_id WHERE d.party_id = :p AND e.for_day = :d",
                 p=world["people"][3], d=day)  # fmt: skip
    again = t.post(f"/team/digest/{day}/send", data={"csrf": csrf(page)})
    assert again.status_code == 422 and "already gone out" in again.text


def test_a_sent_digest_is_never_changed(world):
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="not changed"):
        s.execute(text(
            "INSERT INTO digest.item (edition_id, category, body) SELECT id, 'event', 'x' "
            "FROM digest.edition WHERE sent_at IS NOT NULL LIMIT 1"))  # fmt: skip
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="never deleted"):
        s.execute(text("DELETE FROM digest.edition WHERE sent_at IS NOT NULL"))


def test_team_writes_and_removes_entries(world):
    t = client(world)
    day = (date.today() + timedelta(days=2)).isoformat()
    page = t.get(f"/team/digest?day={day}").text
    token = csrf(page)
    empty = t.post(f"/team/digest/{day}/send", data={"csrf": token})
    assert empty.status_code == 422 and "at least one entry" in empty.text
    r = t.post(f"/team/digest/{day}/entries",
               data={"csrf": token, "category": "weather", "body": "Snow by noon."},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    (item,) = q(world, "SELECT id FROM digest.item WHERE body = 'Snow by noon.'")
    gone = t.post(f"/team/digest/{day}/entries/{item.id}/remove", data={"csrf": token},
                  follow_redirects=False)  # fmt: skip
    assert gone.status_code == 303
    assert not q(world, "SELECT 1 FROM digest.item WHERE id = :i", i=item.id)


def _tomorrow(world) -> str:
    (row,) = q(world, "SELECT for_day FROM digest.edition WHERE sent_at IS NULL AND EXISTS "
                      "(SELECT 1 FROM digest.item i WHERE i.edition_id = digest.edition.id) "
                      "ORDER BY for_day LIMIT 1")  # fmt: skip
    return row.for_day.isoformat()
