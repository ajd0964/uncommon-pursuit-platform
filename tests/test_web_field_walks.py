"""Home site walks (decision 0023): a walk goes street by street, its home sites fixed when it
starts. Each home site gets every check on the asset's checklist, OK or a note with its
photo; a note goes to the office or becomes a service request with its clock. The walk is
complete and dated once every home site has every check, and a second start of a route
resumes the walk under way. Synthetic communities only."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.service.walk import DEFAULT_CHECKS
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_field_walks"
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


def csrf(c, page="/field/walks") -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def start(c, street: str) -> uuid.UUID:
    page = c.get("/field/walks").text
    key = re.search(r"<b>" + street + r'</b>.*?name="route" value="([^"]+)"', page, re.S).group(1)
    r = c.post("/field/walks/start", data={"csrf": csrf(c), "route": key}, follow_redirects=False)
    assert r.status_code == 303
    return uuid.UUID(r.headers["location"].rsplit("/", 1)[1])


def sites(world, walk_id) -> list[str]:
    with world["plain"].connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT sp.code FROM service.walk_site ws JOIN inventory.space sp "
                    "ON sp.id = ws.space_id WHERE ws.walk_id = :w ORDER BY ws.position"
                ),
                {"w": walk_id},
            ).scalars()
        )


def check_id(world, label: str):
    return q(world, "SELECT id FROM service.walk_check WHERE label = :l", l=label)


def test_routes_go_street_by_street_with_the_six_checks(world):
    c = client(world)
    page = c.get("/field/walks").text
    assert "Birch Lane" in page and "Willow Lane" in page
    for label in DEFAULT_CHECKS:
        assert label in page
    walk = start(c, "Birch Lane")
    codes = sites(world, walk)
    assert codes == sorted(codes) and len(codes) >= 15
    # A second start of the same street resumes the walk under way.
    assert f'href="/field/walks/{walk}">Resume' in c.get("/field/walks").text
    with world["plain"].connect() as conn:
        open_route = conn.execute(
            text("SELECT 'street:' || section_id FROM service.walk WHERE id = :w"), {"w": walk}
        ).scalar()
    r = c.post(
        "/field/walks/start", data={"csrf": csrf(c), "route": open_route}, follow_redirects=False
    )
    assert r.headers["location"] == f"/field/walks/{walk}"
    shown = c.get(f"/field/walks/{walk}").text
    assert f'id="site-{codes[0]}"' in shown and "0 of" in shown


def test_ok_and_rest_ok_move_to_the_next_home_site(world):
    c = client(world)
    walk = start(c, "Cedar Court")
    first, second = sites(world, walk)[:2]
    token = csrf(c)
    r = c.post(
        f"/field/walks/{walk}/ok",
        data={"csrf": token, "site": first, "check": str(check_id(world, "Skirting"))},
        follow_redirects=False,
    )
    assert "walk_marked" in r.headers["location"]
    r = c.post(
        f"/field/walks/{walk}/ok", data={"csrf": token, "site": first}, follow_redirects=False
    )
    assert r.headers["location"].startswith(f"/field/walks/{walk}?site={first}")
    assert q(world, "SELECT count(*) FROM service.walk_mark WHERE walk_id = :w", w=walk) == len(
        DEFAULT_CHECKS
    )
    # The page now opens on the next home site.
    page = c.get(r.headers["location"]).text
    assert re.search(r'class="wsite now" id="site-' + second + '"', page)


def test_a_note_becomes_a_request_with_its_clock_and_photo(world):
    c = client(world)
    walk = start(c, "Dogwood Drive")
    site = sites(world, walk)[0]
    r = c.post(
        f"/field/walks/{walk}/note",
        data={
            "csrf": csrf(c),
            "site": site,
            "check": str(check_id(world, "Steps and deck")),
            "words": "Second tread loose",
            "follow_up": "request",
        },
        files={"photo": ("steps.png", PNG, "image/png")},
        follow_redirects=False,
    )
    assert "walk_requested" in r.headers["location"]
    issue = q(
        world,
        "SELECT issue_id FROM service.walk_mark WHERE walk_id = :w AND follow_up = 'request'",
        w=walk,
    )
    assert (
        q(world, "SELECT summary FROM service.service_issue WHERE id = :i", i=issue)
        == "Steps and deck: Second tread loose"
    )
    assert q(world, "SELECT channel FROM service.service_issue WHERE id = :i", i=issue) == (
        "staff_observed"
    )
    assert q(
        world, "SELECT response_due IS NOT NULL FROM service.service_issue WHERE id = :i", i=issue
    )
    assert (
        q(
            world,
            "SELECT count(*) FROM service.issue_photo WHERE issue_id = :i AND stage = 'before'",
            i=issue,
        )
        == 1
    )


def test_a_note_to_the_office_needs_words_and_photo_and_shows_in_the_console(world):
    c = client(world)
    walk = start(c, "Elm Street")
    site = sites(world, walk)[0]
    body = {
        "csrf": csrf(c),
        "site": site,
        "check": str(check_id(world, "Yard and landscaping")),
        "words": "Trailer parked on the lawn",
        "follow_up": "office",
    }
    r = c.post(f"/field/walks/{walk}/note", data=body, follow_redirects=False)
    assert "walk_refused" in r.headers["location"]  # no photo
    assert q(world, "SELECT count(*) FROM service.walk_mark WHERE walk_id = :w", w=walk) == 0
    r = c.post(
        f"/field/walks/{walk}/note",
        data=body,
        files={"photo": ("yard.png", PNG, "image/png")},
        follow_redirects=False,
    )
    assert "walk_marked" in r.headers["location"]
    console = c.get("/team/walks").text
    assert "Trailer parked on the lawn" in console and "Elm Street" in console
    mark = q(world, "SELECT id FROM service.walk_mark WHERE walk_id = :w", w=walk)
    assert c.get(f"/field/walks/photos/{mark}").content == PNG


def test_a_walk_completes_once_every_site_has_every_check_and_is_then_fixed(world):
    c = client(world)
    walk = start(c, "Fir Circle")
    codes = sites(world, walk)
    token = csrf(c)
    for code in codes:
        r = c.post(
            f"/field/walks/{walk}/ok", data={"csrf": token, "site": code}, follow_redirects=False
        )
    assert "walk_done" in r.headers["location"]
    assert q(world, "SELECT completed_at IS NOT NULL FROM service.walk WHERE id = :w", w=walk)
    # A complete walk takes no more marks, and the next start is a new walk.
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(
            text(
                "INSERT INTO service.walk_mark (walk_id, space_id, check_id, outcome) "
                "SELECT :w, ws.space_id, :c, 'ok' FROM service.walk_site ws "
                "WHERE ws.walk_id = :w LIMIT 1"
            ),
            {"w": walk, "c": check_id(world, "Parking")},
        )
    assert start(c, "Fir Circle") != walk
    page = c.get("/field/walks").text
    assert re.search(r"Fir Circle</b>.*?last inspected", page, re.S)


def test_marks_are_append_only_and_a_walk_changes_only_to_complete(world):
    c = client(world)
    walk = start(c, "Hawthorn Lane")
    c.post(f"/field/walks/{walk}/ok", data={"csrf": csrf(c), "site": sites(world, walk)[0]})
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(text("DELETE FROM service.walk_mark WHERE walk_id = :w"), {"w": walk})
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(text("UPDATE service.walk SET route = 'Elsewhere' WHERE id = :w"), {"w": walk})


def test_a_walk_mark_sent_twice_from_the_phone_is_recorded_once(world):
    c = client(world)
    walk = start(c, "Juniper Way")
    site = sites(world, walk)[0]
    h = {
        "X-Field-Client-Id": str(uuid.uuid4()),
        "X-Field-Taken-At": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
    }
    body = {"csrf": csrf(c), "site": site, "check": str(check_id(world, "Parking"))}
    c.post(f"/field/walks/{walk}/ok", data=body, headers=h)
    c.post(f"/field/walks/{walk}/ok", data=body, headers=h)
    assert q(world, "SELECT count(*) FROM service.walk_mark WHERE walk_id = :w", w=walk) == 1
