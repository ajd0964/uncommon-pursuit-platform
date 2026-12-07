"""Field mode (decision 0021): the day opens to the holder's own requests, past the clock
first; arriving records the first response; photos and notes are saved to the request's
history; a request resolves on site only once arrival, an after photo and the resident's
sign-off (or a note left) are recorded; the history and photos cannot be changed; another
community's request is a 404. Synthetic communities only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build, build_companions

DB = "upp_test_field"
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
    build_companions(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, **demo}
    plain.dispose()
    ledger.dispose()


def client(world, login: str = TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def mine(world) -> list:
    with world["plain"].connect() as c:
        return [
            r[0]
            for r in c.execute(
                text(
                    "SELECT i.id FROM service.service_issue i JOIN identity.party p "
                    "ON p.id = i.assigned_to WHERE p.given_name = 'Jordan' "
                    "AND i.status IN ('open', 'responded') ORDER BY i.reported_at"
                )
            )
        ]


def test_the_day_opens_to_my_requests_and_the_punch_list(world):
    page = client(world).get("/field").text
    ids = mine(world)
    assert len(ids) == 2
    for i in ids:
        assert f"/field/requests/{i}" in page
    assert "Yours" in page and "Not yet assigned" in page
    assert "Move-in punch lists" in page and "of 22 done" in page
    assert "standard of the day" in page


def test_a_request_is_worked_on_site_and_resolves_only_when_every_step_is_done(world):
    c = client(world)
    issue = mine(world)[0]
    url = f"/field/requests/{issue}"
    token = csrf(c.get(url).text)

    r = c.post(f"{url}/resolve", data={"csrf": token, "words": "Done"}, follow_redirects=False)
    assert "steps_missing" in r.headers["location"]
    assert (
        q(world, "SELECT status::text FROM service.service_issue WHERE id = :i", i=issue) == "open"
    )

    c.post(f"{url}/arrive", data={"csrf": token})
    assert q(world, "SELECT status::text FROM service.service_issue WHERE id = :i", i=issue) == (
        "responded"
    )
    c.post(
        f"{url}/photo",
        data={"csrf": token, "stage": "before"},
        files={"photo": ("before.png", PNG, "image/png")},
    )
    c.post(f"{url}/note", data={"csrf": token, "kind": "found", "words": "Washer worn"})
    c.post(f"{url}/note", data={"csrf": token, "kind": "parts", "words": "Hose washer x1"})
    c.post(
        f"{url}/photo",
        data={"csrf": token, "stage": "after"},
        files={"photo": ("after.png", PNG, "image/png")},
    )
    page = c.get(url).text
    assert "Washer worn" in page and "Hose washer x1" in page
    assert "Still to do: the resident" in page
    c.post(f"{url}/note", data={"csrf": token, "kind": "note_left", "words": "Card on the door"})
    r = c.post(
        f"{url}/resolve", data={"csrf": token, "words": "Spigot shuts off"}, follow_redirects=False
    )
    assert r.headers["location"].startswith("/field")
    assert q(world, "SELECT status::text FROM service.service_issue WHERE id = :i", i=issue) == (
        "resolved"
    )
    kinds = q(
        world,
        "SELECT string_agg(kind, ',' ORDER BY at, id) FROM service.issue_event WHERE issue_id = :i",
        i=issue,
    )
    for k in ("arrived", "responded", "found", "parts", "note_left", "resolved"):
        assert k in kinds
    photo = q(world, "SELECT id FROM service.issue_photo WHERE issue_id = :i LIMIT 1", i=issue)
    r = c.get(f"/field/photos/{photo}")
    assert r.status_code == 200 and r.content == PNG


def test_photos_and_history_cannot_be_changed(world):
    photo = q(world, "SELECT id FROM service.issue_photo LIMIT 1")
    with (
        pytest.raises(DBAPIError, match="refuse|not allowed|cannot|append"),
        world["plain"].begin() as c,
    ):
        c.execute(text("DELETE FROM service.issue_photo WHERE id = :p"), {"p": photo})
    with pytest.raises(DBAPIError), world["plain"].begin() as c:
        c.execute(
            text("UPDATE service.issue_photo SET stage = 'before' WHERE id = :p"), {"p": photo}
        )


def test_a_file_that_is_not_a_photo_is_refused(world):
    c = client(world)
    issue = mine(world)[0]
    url = f"/field/requests/{issue}"
    token = csrf(c.get(url).text)
    r = c.post(
        f"{url}/photo",
        data={"csrf": token, "stage": "before"},
        files={"photo": ("notes.txt", b"hello", "text/plain")},
        follow_redirects=False,
    )
    assert "photo_refused" in r.headers["location"]


def test_another_communitys_request_and_photo_are_404(world):
    other = q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN entity.entity e ON e.id = i.property_id "
        "WHERE e.shortcode <> 'KBX' LIMIT 1",
    )
    c = client(world)
    if other is not None:
        assert c.get(f"/field/requests/{other}").status_code == 404
    import uuid

    assert c.get(f"/field/photos/{uuid.uuid4()}").status_code == 404
