"""Field PR 4 (decision 0024): the move-in punch list worked item by item, keys handed over
only at 100%, and the Recovery Sequence on the phone in its five steps, with the gesture
guideline shown and never enforced. Synthetic communities only."""

from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.service.punch import DEFAULT_ITEMS
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_field_punch"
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


def csrf(c, page="/field") -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def punch_id(world):
    return q(world, "SELECT id FROM service.inspection WHERE kind = 'move_in_punch_list'")


def test_the_punch_list_opens_from_today_with_its_items(world):
    c = client(world)
    p = punch_id(world)
    assert f"/field/punch/{p}" in c.get("/field").text
    page = c.get(f"/field/punch/{p}").text
    for _area, label in DEFAULT_ITEMS[:3] + DEFAULT_ITEMS[-2:]:
        assert label in page
    assert "at 100%" in page
    assert q(world, "SELECT items_total FROM service.inspection WHERE id = :i", i=p) == len(
        DEFAULT_ITEMS
    )


def test_keys_are_refused_until_every_item_is_done_then_handed_over(world):
    c = client(world)
    p = punch_id(world)
    c.get(f"/field/punch/{p}")
    token = csrf(c, f"/field/punch/{p}")
    r = c.post(f"/field/punch/{p}/keys", data={"csrf": token}, follow_redirects=False)
    assert "keys_refused" in r.headers["location"]
    with world["plain"].connect() as conn:
        items = list(
            conn.execute(
                text(
                    "SELECT id FROM service.punch_item WHERE inspection_id = :i ORDER BY position"
                ),
                {"i": p},
            ).scalars()
        )
    # One item done with its photo, one reopened and done again, the rest done.
    c.post(
        f"/field/punch/{p}/mark",
        data={"csrf": token, "item": str(items[0])},
        files={"photo": ("carpet.png", PNG, "image/png")},
    )
    c.post(f"/field/punch/{p}/mark", data={"csrf": token, "item": str(items[1]), "done": "1"})
    c.post(f"/field/punch/{p}/mark", data={"csrf": token, "item": str(items[1]), "done": "0"})
    assert q(world, "SELECT items_complete FROM service.inspection WHERE id = :i", i=p) == 1
    for item in items[1:]:
        r = c.post(
            f"/field/punch/{p}/mark",
            data={"csrf": token, "item": str(item)},
            follow_redirects=False,
        )
    assert "punch_complete" in r.headers["location"]
    assert q(world, "SELECT completed_at IS NOT NULL FROM service.inspection WHERE id = :i", i=p)
    mark = q(world, "SELECT id FROM service.punch_mark WHERE photo IS NOT NULL")
    assert c.get(f"/field/punch/photos/{mark}").content == PNG
    r = c.post(f"/field/punch/{p}/keys", data={"csrf": token}, follow_redirects=False)
    assert "keys_handed" in r.headers["location"]
    assert (
        q(
            world,
            "SELECT count(*) FROM agreement.move_event m JOIN service.inspection i "
            "ON i.agreement_id = m.agreement_id WHERE i.id = :i AND m.kind = 'move_in'",
            i=p,
        )
        == 1
    )
    # A completed list is closed.
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(
            text("INSERT INTO service.punch_mark (item_id, done) VALUES (:i, false)"),
            {"i": items[0]},
        )


def late_request(world):
    return q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id "
        "WHERE i.status IN ('open', 'responded') AND (c.response_late OR c.resolution_late) "
        "AND NOT EXISTS (SELECT 1 FROM service.recovery_case r WHERE r.issue_id = i.id) "
        "ORDER BY i.reported_at LIMIT 1",
    )


def test_recovery_runs_in_order_and_closes_on_their_words(world):
    c = client(world)
    issue = late_request(world)
    assert issue, "the demo has a request past its clock"
    assert f"/field/requests/{issue}/recovery" in c.get(f"/field/requests/{issue}").text
    base = f"/field/requests/{issue}/recovery"
    token = csrf(c, base)
    c.post(f"{base}/open", data={"csrf": token})
    # Out of order: the apology before the acknowledgement is not recorded.
    c.post(f"{base}/apologize", data={"csrf": token, "words": "We missed the morning window."})
    assert (
        q(world, "SELECT apologized_at FROM service.recovery_case WHERE issue_id = :i", i=issue)
        is None
    )
    c.post(f"{base}/acknowledge", data={"csrf": token})
    r = c.post(f"{base}/apologize", data={"csrf": token, "words": "Sorry"}, follow_redirects=False)
    assert "recovery_incomplete" in r.headers["location"]
    c.post(f"{base}/apologize", data={"csrf": token, "words": "We missed the morning window."})
    c.post(f"{base}/act", data={"csrf": token, "by": "2026-12-31T12:00"})
    c.post(f"{base}/gesture", data={"csrf": token, "kind": "credit", "amount": "75"})
    r = c.post(
        f"{base}/confirm",
        data={"csrf": token, "words": "All fixed, thank you."},
        follow_redirects=False,
    )
    assert "recovery_complete" in r.headers["location"]
    row = q(
        world,
        "SELECT their_confirmation FROM service.recovery_case WHERE issue_id = :i",
        i=issue,
    )
    assert row == "All fixed, thank you."
    assert (
        q(
            world,
            "SELECT g.authority_code || ' ' || g.amount || ' ' || g.over_guideline FROM "
            "service.gesture g JOIN service.recovery_case r ON r.gesture_id = g.id "
            "WHERE r.issue_id = :i",
            i=issue,
        )
        == "authority.maintenance_technician 75.00 false"
    )


def test_a_gesture_above_the_guideline_is_never_refused_but_needs_its_judgment(world):
    c = client(world)
    issue = late_request(world)
    base = f"/field/requests/{issue}/recovery"
    token = csrf(c, base)
    c.post(f"{base}/open", data={"csrf": token})
    c.post(f"{base}/acknowledge", data={"csrf": token})
    c.post(f"{base}/apologize", data={"csrf": token, "words": "The repair took two visits."})
    c.post(f"{base}/act", data={"csrf": token, "by": "2026-12-31T12:00"})
    r = c.post(
        f"{base}/gesture",
        data={"csrf": token, "kind": "gift_card", "amount": "300"},
        follow_redirects=False,
    )
    assert "gesture_incomplete" in r.headers["location"]
    r = c.post(
        f"{base}/gesture",
        data={
            "csrf": token,
            "kind": "gift_card",
            "amount": "300",
            "judgment": "Third missed visit this month; the household lost a day's work.",
        },
        follow_redirects=False,
    )
    assert "recovery_step" in r.headers["location"]
    assert (
        q(
            world,
            "SELECT count(*) FROM service.daily_log_entry WHERE kind = 'authority_overage' "
            "AND body LIKE 'Gift card%'",
        )
        == 1
    )


def test_a_recovery_step_sent_twice_from_the_phone_is_recorded_once(world):
    c = client(world)
    # A recovery also opens on an unhappy resident before any clock passes.
    issue = q(
        world,
        "SELECT i.id FROM service.service_issue i WHERE i.status IN ('open', 'responded') "
        "AND NOT EXISTS (SELECT 1 FROM service.recovery_case r WHERE r.issue_id = i.id) "
        "ORDER BY i.reported_at LIMIT 1",
    )
    base = f"/field/requests/{issue}/recovery"
    token = csrf(c, base)
    h = {"X-Field-Client-Id": str(uuid.uuid4())}
    c.post(f"{base}/open", data={"csrf": token}, headers=h)
    c.post(f"{base}/open", data={"csrf": token}, headers=h)
    assert q(world, "SELECT count(*) FROM service.recovery_case WHERE issue_id = :i", i=issue) == 1
