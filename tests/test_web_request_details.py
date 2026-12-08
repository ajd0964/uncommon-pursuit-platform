"""Request details (decision 0048): entry permission, best times, pets and a note, and the
resident's own photos, set by the resident and read by the team and the field phone; the
rating on a closed job is the service survey, linked from the request. Synthetic only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, _demo_photo, build

DB = "upp_test_request_details"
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


def _new_request(world, login_ix: int, **extra) -> tuple[TestClient, str]:
    r = client(world, world["logins"][login_ix])
    page = r.get("/requests/new").text
    assert "If you're not home" in page and "Times that suit you" in page
    data = {
        "csrf": csrf(page),
        "kind": "routine_maintenance",
        "their_words": "The screen door closer is broken.",
        **extra,
    }
    files = extra.pop("_files", None)
    data.pop("_files", None)
    sent = r.post("/requests/new", data=data, files=files, follow_redirects=False)
    assert sent.status_code == 303
    return r, sent.headers["location"].split("?")[0]


def test_a_resident_says_how_to_come_in_and_sends_photos(world):
    r, where = _new_request(
        world,
        3,
        entry="may_enter",
        windows=["weekday_morning", "saturday_morning", "midnight"],
        pets="A cat who hides",
        note="Key is with the neighbor.",
        _files=[
            ("photos", ("door.png", _demo_photo(40, 30), "image/png")),
            ("photos", ("notes.txt", b"not a photo", "text/plain")),
        ],
    )
    issue = where.rsplit("/", 1)[1]
    (acc,) = q(world, "SELECT * FROM service.issue_access_now WHERE issue_id = :i", i=issue)
    assert acc.entry == "may_enter"
    assert acc.windows == ["weekday_morning", "saturday_morning"]  # unknown times dropped
    assert acc.pets == "A cat who hides" and acc.note == "Key is with the neighbor."
    pics = q(world, "SELECT id, stage FROM service.issue_photo WHERE issue_id = :i", i=issue)
    assert [p.stage for p in pics] == ["before"]  # the text file was refused, the photo kept
    page = r.get(where).text
    assert "You may come in if I&#39;m not home." in page and "/request-photos/" in page
    assert r.get(f"/request-photos/{pics[0].id}").content.startswith(b"\x89PNG")
    # Another resident cannot see it.
    other = client(world, world["logins"][4])
    assert other.get(f"/request-photos/{pics[0].id}").status_code == 404

    # The team and the field phone read it; the resident's photo is not the visit's own.
    t = client(world)
    team_page = t.get(f"/team/requests/{issue}").text
    assert "May Enter" in team_page and "A cat who hides" in team_page
    field_page = t.get(f"/field/requests/{issue}").text
    assert "1 photo from the resident" in field_page
    assert "0 photos" in field_page  # before photos still the technician's step


def test_details_change_while_open_and_keep_their_history(world):
    r, where = _new_request(world, 4)
    issue = where.rsplit("/", 1)[1]
    assert "We'll call before we visit." in r.get(where).text
    page = r.get(f"{where}/details").text
    bad = r.post(f"{where}/details", data={"csrf": csrf(page), "entry": "whenever"})
    assert bad.status_code == 422 and "how you&#39;d like us to come in" in bad.text
    ok = r.post(
        f"{where}/details",
        data={"csrf": csrf(page), "entry": "be_home", "windows": ["weekday_evening"]},
        follow_redirects=False,
    )
    assert ok.status_code == 303 and "details_saved" in ok.headers["location"]
    r.post(
        f"{where}/details",
        data={"csrf": csrf(page), "entry": "call_first"},
        follow_redirects=False,
    )
    rows = q(
        world,
        "SELECT entry FROM service.issue_access WHERE issue_id = :i ORDER BY created_at",
        i=issue,
    )
    assert [x.entry for x in rows] == ["be_home", "call_first"]
    (now,) = q(world, "SELECT entry FROM service.issue_access_now WHERE issue_id = :i", i=issue)
    assert now.entry == "call_first"
    # Resolved, the details are closed to change.
    t = client(world)
    tp = t.get(f"/team/requests/{issue}").text
    t.post(f"/team/requests/{issue}/resolve", data={"csrf": csrf(tp), "note": "Replaced."})
    assert r.get(f"{where}/details").status_code == 404


def test_the_record_holds_only_what_it_should(world):
    (issue,) = q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN service.issue_access a ON "
        "a.issue_id = i.id LIMIT 1",
    )
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="append-only|cannot"):
        s.execute(
            text("UPDATE service.issue_access SET entry = 'be_home' WHERE issue_id = :i"),
            {"i": issue.id},
        )
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="check"):
        s.execute(
            text(
                "INSERT INTO service.issue_access (issue_id, entry, windows) VALUES "
                "(:i, 'may_enter', ARRAY['sunday_night'])"
            ),
            {"i": issue.id},
        )


def test_a_closed_job_links_to_its_rating(world):
    """The rating on every closed job is the service survey; the request links to it."""
    from datetime import UTC, datetime, timedelta

    from upp.service.access import rating_link

    (row,) = q(
        world,
        "SELECT i.id, i.party_id, i.property_id, i.agreement_id FROM service.service_issue i "
        "WHERE i.party_id IS NOT NULL AND i.status IN ('open', 'responded') "
        "ORDER BY i.reported_at LIMIT 1",
    )
    today = datetime.now(UTC).date()
    with Session(world["plain"]) as s:
        assert rating_link(s, row.id, row.party_id, today) is None
        sv = s.execute(text("SELECT id FROM survey.survey WHERE kind = 'service' LIMIT 1")).scalar()
        assert sv is not None, "the demonstration carries a service survey"
        inv = s.execute(
            text(
                "INSERT INTO survey.invitation (survey_id, property_id, agreement_id, party_id, "
                "reason, subject_key, subject_id, token_hash, delivery, expires_on) VALUES "
                "(:sv, :p, :a, :party, 'service', :k, :i, :h, 'portal', :e) RETURNING id"
            ),
            {
                "sv": sv,
                "p": row.property_id,
                "a": row.agreement_id,
                "party": row.party_id,
                "k": str(row.id),
                "i": row.id,
                "h": bytes(32),
                "e": today + timedelta(days=7),
            },
        ).scalar_one()
        assert rating_link(s, row.id, row.party_id, today) == inv
        s.rollback()
