"""Review pass PR I (decision 0036): a Reviews section on every property. Resident reviews
from the portal and online reviews brought in by the team, with one reply each; dated site
ratings; residents see only their own review. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.reputation import service as rep
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build


def _local_today() -> date:
    """The demonstration community's own day (America/Detroit): the platform dates entries
    by the property's local day, not the machine's UTC date."""
    return datetime.now(ZoneInfo("America/Detroit")).date()


DB = "upp_test_reviews"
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
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_reviews_tab_shows_figures_reviews_and_site_ratings(world):
    c = client(world)
    community = c.get("/team/community").text
    assert '<a href="/team/community/reviews">Reviews <span>6</span></a>' in community
    page = c.get("/team/community/reviews").text
    assert '<h1 class="serif">Reviews</h1>' in page
    # Google 4.2 x 138 and Facebook 4.4 x 41 are fresh; Yelp's reading is 200 days old.
    assert "4.2 <span" in page and "179 reviews on 2 sites" in page
    assert page.count('<span class="pill urgent">Stale</span>') == 1
    assert "+0.2" in page  # Google moved from 4.0
    assert "3 resident reviews; shown from 5" in page
    assert "Resident, home site" in page and "M. R." in page
    assert "1 at 3 stars or fewer" in page  # the 2-star review has no reply; the 3 does
    low = c.get("/team/community/reviews?show=low").text
    assert "M. R." in low and "D. K." not in low


def test_reply_once_and_words_never_change(world):
    c = client(world)
    token = csrf(c.get("/team/community/reviews").text)
    with Session(world["plain"]) as s:
        rid = s.execute(
            text("SELECT id FROM reputation.review WHERE reviewer = 'M. R.'")
        ).scalar_one()
    r = c.post(
        f"/team/community/reviews/{rid}/reply",
        data={"csrf": token, "response": "We're sorry. Our manager will call you today."},
        follow_redirects=False,
    )
    assert r.status_code == 303
    again = c.post(f"/team/community/reviews/{rid}/reply", data={"csrf": token, "response": "x"})
    assert again.status_code == 422 and "already has a reply" in again.text
    with Session(world["plain"]) as s:
        for sql in (
            "UPDATE reputation.review SET rating = 5 WHERE id = :r",
            "DELETE FROM reputation.review WHERE id = :r",
        ):
            with pytest.raises(DBAPIError):
                s.execute(text(sql), {"r": rid})
            s.rollback()


def test_team_brings_in_online_reviews_and_site_ratings(world):
    c = client(world)
    token = csrf(c.get("/team/community/reviews").text)
    today = _local_today().isoformat()
    ok = c.post(
        "/team/community/reviews/online",
        data={
            "csrf": token,
            "source": "yelp",
            "rating": "4",
            "reviewed_on": today,
            "reviewer": "T. W.",
            "body": "Quiet and well kept.",
            "link": "https://example.com/review/1",
        },  # fmt: skip
        follow_redirects=False,
    )
    assert ok.status_code == 303
    bad = c.post(
        "/team/community/reviews/online",
        data={
            "csrf": token,
            "source": "yelp",
            "rating": "4",
            "reviewed_on": today,
            "link": "http://example.com",
        },  # fmt: skip
    )
    assert bad.status_code == 422 and "must begin with https://" in bad.text
    rating = c.post(
        "/team/community/reviews/ratings",
        data={
            "csrf": token,
            "platform": "yelp",
            "rating": "3.9",
            "review_count": "11",
            "observed_on": today,
        },  # fmt: skip
        follow_redirects=False,
    )
    assert rating.status_code == 303
    page = c.get("/team/community/reviews").text
    assert "T. W." in page and "Stale" not in page  # Yelp is fresh again
    assert "190 reviews on 3 sites" in page
    for bad_rating, why in (("6", "runs from 1.0 to 5.0"), ("four", "must be numbers")):
        r = c.post(
            "/team/community/reviews/ratings",
            data={
                "csrf": token,
                "platform": "google",
                "rating": bad_rating,
                "review_count": "1",
                "observed_on": today,
            },  # fmt: skip
        )
        assert r.status_code == 422 and why in r.text


def test_resident_reviews_their_own_community_and_sees_only_their_own(world):
    login = world["logins"][5]
    c = client(world, login)
    account = c.get("/account").text
    assert 'href="/review"' in account
    page = c.get("/review").text
    assert "How Are We Doing?" in page and "Repairs done fast" not in page
    token = csrf(page)
    r = c.post(
        "/review",
        data={"csrf": token, "rating": "4", "title": "Friendly office", "body": "Kind staff."},
        follow_redirects=False,
    )
    assert r.status_code == 303
    mine = c.get("/review?done=review_thanks").text
    assert "Your review reached the community team" in mine and "Friendly office" in mine
    again = c.post("/review", data={"csrf": token, "rating": "5"})
    assert again.status_code == 422 and "You reviewed us recently" in again.text
    assert c.get("/team/community/reviews", follow_redirects=False).status_code in (303, 403)
    team = client(world).get("/team/community/reviews").text
    assert "Friendly office" in team


def test_resident_cannot_write_a_review_as_someone_else(world):
    """The database refuses a resident's review for another person or another community."""
    with Session(world["plain"]) as s:
        other = s.execute(
            text("SELECT party_id FROM reputation.review WHERE source = 'resident' LIMIT 1")
        ).scalar_one()
    c = client(world, world["logins"][6])
    token = csrf(c.get("/review").text)
    # The form takes no party or property from the browser; extra fields are ignored.
    r = c.post(
        "/review",
        data={"csrf": token, "rating": "1", "party_id": str(other), "property_id": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with Session(world["plain"]) as s:
        n = s.execute(
            text("SELECT count(*) FROM reputation.review WHERE party_id = :o"), {"o": other}
        ).scalar()
    assert n == 1


def test_service_rules():
    today = date(2026, 12, 8)
    with pytest.raises(rep.ReviewRefused, match="one to five"):
        rep._stars("7")
    with pytest.raises(rep.ReviewRefused, match="future"):
        rep.add_online_review(
            None, None, source="google", rating=5, reviewed_on=today + timedelta(1), today=today
        )
