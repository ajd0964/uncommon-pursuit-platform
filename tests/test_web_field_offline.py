"""Field mode without signal (decision 0022): an action saved on the phone carries an id and
the phone's time; the server records each id once, uses the phone's time when it is no more
than five minutes ahead and no more than three days old (and never before the request was
reported), and keeps both times. Report something records a need with its clock from the
phone's time and the photo as its before photo. Synthetic communities only."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_field_offline"
TEAM = "jordan@kingsbrook.example"
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x35\x81"
    b"\x84\x00\x00\x00\x00IEND\xaeB`\x82"
)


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


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get("/field/report").text).group(1)


def an_open_request(world):
    return q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN identity.party p ON p.id = i.assigned_to "
        "WHERE p.given_name = 'Jordan' AND i.status = 'open' ORDER BY i.reported_at LIMIT 1",
    )


def headers(at: datetime, cid: uuid.UUID | None = None) -> dict:
    return {"X-Field-Client-Id": str(cid or uuid.uuid4()), "X-Field-Taken-At": at.isoformat()}


def test_an_action_sent_twice_is_recorded_once(world):
    c = client(world)
    issue = an_open_request(world)
    h = headers(datetime.now(UTC))
    body = {"csrf": csrf(c), "kind": "found", "words": "Sent twice from the van"}
    c.post(f"/field/requests/{issue}/note", data=body, headers=h)
    c.post(f"/field/requests/{issue}/note", data=body, headers=h)
    assert (
        q(
            world,
            "SELECT count(*) FROM service.issue_event WHERE issue_id = :i AND note = :n",
            i=issue,
            n="Sent twice from the van",
        )
        == 1
    )


def test_the_phones_time_is_used_and_both_times_are_kept(world):
    c = client(world)
    issue = an_open_request(world)
    reported = q(world, "SELECT reported_at FROM service.service_issue WHERE id = :i", i=issue)
    phone = max(reported + timedelta(seconds=30), datetime.now(UTC) - timedelta(minutes=9))
    cid = uuid.uuid4()
    c.post(f"/field/requests/{issue}/arrive", data={"csrf": csrf(c)}, headers=headers(phone, cid))
    at = q(
        world,
        "SELECT at FROM service.issue_event WHERE issue_id = :i AND kind = 'arrived'",
        i=issue,
    )
    assert abs((at - phone).total_seconds()) < 1
    assert q(world, "SELECT responded_at FROM service.service_issue WHERE id = :i", i=issue) == at
    assert q(world, "SELECT phone_at FROM service.field_submission WHERE client_id = :c", c=cid)


def test_a_phone_clock_far_ahead_is_not_trusted(world):
    c = client(world)
    issue = an_open_request(world) or q(
        world, "SELECT id FROM service.service_issue WHERE status = 'responded' LIMIT 1"
    )
    ahead = datetime.now(UTC) + timedelta(hours=2)
    cid = uuid.uuid4()
    c.post(
        f"/field/requests/{issue}/note",
        data={"csrf": csrf(c), "kind": "parts", "words": "Clock ahead"},
        headers=headers(ahead, cid),
    )
    used = q(world, "SELECT used_at FROM service.field_submission WHERE client_id = :c", c=cid)
    assert used < datetime.now(UTC) + timedelta(minutes=1)


def test_report_something_records_the_need_its_clock_and_photo(world):
    c = client(world)
    site = q(
        world,
        "SELECT code FROM inventory.space WHERE space_type = 'lot' ORDER BY code OFFSET 5 LIMIT 1",
    )
    phone = datetime.now(UTC) - timedelta(minutes=20)
    r = c.post(
        "/field/report",
        data={
            "csrf": csrf(c),
            "site": site,
            "category": "routine_maintenance",
            "summary": "Skirting panel loose on the north side",
        },
        files={"photo": ("skirting.png", PNG, "image/png")},
        headers=headers(phone),
        follow_redirects=False,
    )
    assert r.status_code == 303 and "/field/requests/" in r.headers["location"]
    issue = r.headers["location"].split("/field/requests/")[1].split("?")[0]
    row_channel = q(world, "SELECT channel::text FROM service.service_issue WHERE id = :i", i=issue)
    assert row_channel == "staff_observed"
    reported = q(world, "SELECT reported_at FROM service.service_issue WHERE id = :i", i=issue)
    assert abs((reported - phone).total_seconds()) < 1
    assert q(world, "SELECT response_due FROM service.service_issue WHERE id = :i", i=issue)
    assert q(world, "SELECT count(*) FROM service.issue_photo WHERE issue_id = :i", i=issue) == 1
    assert (
        q(
            world,
            "SELECT sp.code FROM service.service_issue i JOIN inventory.space sp "
            "ON sp.id = i.space_id WHERE i.id = :i",
            i=issue,
        )
        == site
    )


def test_a_site_that_is_not_the_communitys_is_refused(world):
    c = client(world)
    r = c.post(
        "/field/report",
        data={"csrf": csrf(c), "site": "ZZZ9", "category": "other", "summary": "Nowhere"},
        follow_redirects=False,
    )
    assert "report_incomplete" in r.headers["location"]


def test_the_service_worker_and_offline_page_are_served(world):
    c = client(world)
    r = c.get("/field/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["service-worker-allowed"] == "/field"
    assert "upp-field" in r.text
    assert "No signal" in c.get("/field/offline").text
