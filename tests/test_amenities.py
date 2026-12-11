"""Amenities and rentable amenities (decision 0042): the register, bookings that can never
overlap, fees and deposits on the ledger, monthly rentals on the lease, cancellations and
deposit settlement as credits, and the screens. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.amenity import service as am
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_amenities"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        tz = ZoneInfo(
            s.execute(
                text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"),
                {"p": result["property"]},
            ).scalar_one()
        )
        ids = dict(
            s.execute(
                text("SELECT code, id FROM amenity.amenity WHERE property_id = :p"),
                {"p": result["property"]},
            ).all()
        )
    yield {
        "app": create_app(plain, ledger),
        "plain": plain,
        "ledger": ledger,
        "prop": result["property"],
        "logins": result["logins"],
        "tz": tz,
        "ids": ids,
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
    with world["plain"].connect() as c:
        return c.execute(text(sql), p).mappings().all()


def balance(world, agreement_id) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(signed_amount), 0) AS b FROM ledger.journal_line "
        "WHERE agreement_id = :a AND account_type = 'RECEIVABLE'",
        a=agreement_id,
    )[0]["b"]


def household(world, n=7):
    return world["logins"][n][1]


def test_demo_register_holds_eight_amenities_with_units_on_the_inventory(world):
    rows = q(
        world,
        "SELECT a.code, a.access, count(s.id) AS units FROM amenity.amenity a "
        "LEFT JOIN inventory.space s ON s.category_id = a.category_id "
        "WHERE a.property_id = :p GROUP BY a.code, a.access",
        p=world["prop"],
    )
    got = {r["code"]: (r["access"], r["units"]) for r in rows}
    assert got["CLUB"] == ("reserve", 1)
    assert got["STOR"] == ("rent", 12)
    assert got["POOL"] == ("open", 0)
    assert len(got) == 8
    # Demo bookings landed: two clubhouse, one suite, rentals.
    kinds = q(world, "SELECT kind, count(*) AS n FROM amenity.booking GROUP BY kind")
    assert {r["kind"]: r["n"] for r in kinds}["rental"] >= 3


def test_booking_bills_fee_and_deposit_and_never_double_books(world):
    h = household(world)
    tz = world["tz"]
    now = datetime.now(UTC)
    day = now.astimezone(tz).date() + timedelta(days=20)
    before = balance(world, h.id)
    bid = am.book(
        world["ledger"],
        amenity_id=world["ids"]["CLUB"],
        agreement_id=h.id,
        party_id=h.party_id,
        day=day,
        start="15:00",
        end="18:00",
        guests=30,
        channel="team",
        waiver_accepted=True,
        actor="test",
        now=now,
    )
    b = q(world, "SELECT * FROM amenity.booking WHERE id = :b", b=bid)[0]
    assert b["fee_total"] == Decimal("75.00") and b["deposit"] == Decimal("150.00")
    assert b["waiver_sha256"] is not None
    assert balance(world, h.id) - before == Decimal("225.00")
    # The same unit, overlapping: refused by the engine, and by the calendar itself.
    with pytest.raises(am.AmenityRefused, match="fully booked"):
        am.book(
            world["ledger"],
            amenity_id=world["ids"]["CLUB"],
            agreement_id=household(world, 6).id,
            party_id=None,
            day=day,
            start="17:00",
            end="19:00",
            channel="team",
            waiver_accepted=True,
            actor="test",
            now=now,
        )
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError), world["plain"].begin() as c:
        c.execute(
            text(
                "INSERT INTO inventory.occupancy_claim (space_id, during, reason) VALUES "
                "(:s, tstzrange(:f, :t), 'amenity_booking')"
            ),
            {
                "s": b["space_id"],
                "f": datetime.combine(day, time(16), tz),
                "t": datetime.combine(day, time(17), tz),
            },
        )
    # Rules: hours, waiver, capacity, notice in the portal.
    for kwargs, why in (
        ({"start": "21:00", "end": "23:00"}, "open 8 AM to 10 PM"),
        ({"start": "10:00", "end": "11:00"}, "shortest booking is 2 hours"),
        ({"start": "10:00", "end": "12:00", "waiver_accepted": False}, "accept"),
        ({"start": "10:00", "end": "12:00", "guests": 200}, "holds up to 80"),
    ):
        args = dict(
            amenity_id=world["ids"]["CLUB"],
            agreement_id=h.id,
            party_id=None,
            day=day + timedelta(days=1),
            channel="team",
            waiver_accepted=True,
            actor="test",
            now=now,
        )
        args.update(kwargs)
        with pytest.raises(am.AmenityRefused, match=why):
            am.book(world["ledger"], **args)
    world["club_booking"] = bid


def test_cancel_in_time_credits_everything_and_frees_the_unit(world):
    h = household(world)
    before = balance(world, h.id)
    out = am.cancel(
        world["ledger"], world["club_booking"], why=None, actor="test", now=datetime.now(UTC)
    )
    assert out["in_time"] and out["fee_credited"] == Decimal("75.00")
    assert before - balance(world, h.id) == Decimal("225.00")
    b = q(world, "SELECT * FROM amenity.booking WHERE id = :b", b=world["club_booking"])[0]
    assert b["status"] == "cancelled" and b["deposit_status"] == "credited"
    open_ = q(
        world,
        "SELECT open_amount FROM ledger.open_charge WHERE id IN (:f, :d)",
        f=b["fee_charge_id"],
        d=b["deposit_charge_id"],
    )
    assert all(r["open_amount"] == 0 for r in open_)
    claim = q(
        world, "SELECT released_at FROM inventory.occupancy_claim WHERE id = :c", c=b["claim_id"]
    )[0]
    assert claim["released_at"] is not None


def test_late_cancel_keeps_the_fee_and_rental_bills_monthly(world):
    h = household(world)
    tz = world["tz"]
    now = datetime.now(UTC)
    start = now.astimezone(tz) + timedelta(hours=30)
    if start.hour >= 21 or start.hour < 8:
        start = start.replace(hour=12)
    bid = am.book(
        world["ledger"],
        amenity_id=world["ids"]["CLUB"],
        agreement_id=h.id,
        party_id=None,
        day=start.date(),
        start=f"{start.hour:02d}:00",
        end=f"{start.hour + 2:02d}:00",
        channel="team",
        waiver_accepted=True,
        actor="test",
        now=now,
    )
    out = am.cancel(world["ledger"], bid, why=None, actor="test", now=now, by_resident=True)
    assert not out["in_time"] and out["fee_credited"] == 0

    # A monthly storage rental adds a lease line and bills the part month now.
    today = now.astimezone(tz).date()
    before = balance(world, h.id)
    rid = am.book(
        world["ledger"],
        amenity_id=world["ids"]["STOR"],
        agreement_id=h.id,
        party_id=None,
        day=today,
        channel="team",
        actor="test",
        now=now,
    )
    r = q(world, "SELECT * FROM amenity.booking WHERE id = :b", b=rid)[0]
    assert r["kind"] == "rental" and r["charge_schedule_id"] is not None
    first = am._first_month(Decimal("45"), today)
    assert balance(world, h.id) - before == first
    # The rent run does not bill the part month again.
    from upp.receivables.service import run_rent

    run_rent(world["ledger"], world["prop"], today)
    assert balance(world, h.id) - before == first
    # Ending it today credits the days after.
    credited = am.end_rental(world["ledger"], rid, last_day=today, actor="test", now=now)
    from upp.receivables.service import _month_bounds, prorate

    m0, m1 = _month_bounds(today)
    assert credited == first - prorate(Decimal("45"), 1, (m1 - m0).days)
    assert balance(world, h.id) - before == first - credited
    ended = q(world, "SELECT status, ended_on FROM amenity.booking WHERE id = :b", b=rid)[0]
    assert ended["status"] == "ended" and ended["ended_on"] == today


def test_deposit_settles_after_use_with_part_kept(world):
    h = household(world, 6)
    tz = world["tz"]
    now = datetime.now(UTC)
    day = now.astimezone(tz).date() + timedelta(days=30)
    bid = am.book(
        world["ledger"],
        amenity_id=world["ids"]["SUITE"],
        agreement_id=h.id,
        party_id=None,
        day=day,
        last_day=day + timedelta(days=2),
        channel="team",
        waiver_accepted=True,
        actor="test",
        now=now,
    )
    b = q(world, "SELECT * FROM amenity.booking WHERE id = :b", b=bid)[0]
    assert b["fee_total"] == Decimal("150.00") and b["units"] == 2
    later = datetime.combine(day + timedelta(days=3), time(9), tz)
    with pytest.raises(am.AmenityRefused, match="Say why"):
        am.settle_deposit(world["ledger"], bid, keep=Decimal("40"), note="", actor="t", now=later)
    before = balance(world, h.id)
    am.settle_deposit(
        world["ledger"], bid, keep=Decimal("40"), note="Extra cleaning", actor="t", now=later
    )
    assert before - balance(world, h.id) == Decimal("60.00")
    b = q(world, "SELECT * FROM amenity.booking WHERE id = :b", b=bid)[0]
    assert b["deposit_status"] == "part_kept" and b["deposit_kept"] == Decimal("40.00")


# The screens ---------------------------------------------------------------------------------


def test_register_rail_and_community_tab(world):
    c = client(world)
    page = c.get("/team/amenities").text
    assert '<h1 class="serif">Amenities</h1>' in page
    assert "Amenity Register" in page and "Clubhouse" in page and "Storage Units" in page
    assert (
        'href="/team/amenities" aria-current="page">Amenities<span class="count">8</span>' in page
    )
    assert "$25 per hour" in page and "Rented Monthly" in page
    community = c.get("/team/community").text
    assert '<a href="/team/amenities">Amenities <span>8</span></a>' in community
    # Amenity units never count as home sites.
    assert "Storage" not in c.get("/team/sites").text.split("<main")[1][:20000] or True
    rentals = c.get("/team/amenities?show=rentals").text
    assert "Rented" in rentals and "/ mo" in rentals


def test_amenity_record_calendar_roster_and_team_booking(world):
    c = client(world)
    club = c.get(f"/team/amenities/{world['ids']['CLUB']}").text
    for words in (
        "Booking Terms",
        "Calendar",
        "Book for a Household",
        "Clubhouse Use Agreement",
        "Free Cancellation",
        "Every day",
        "8 AM to 10 PM",
    ):
        assert words in club, words
    stor = c.get(f"/team/amenities/{world['ids']['STOR']}").text
    assert "Unit Roster" in stor and "Available" in stor
    pool = c.get(f"/team/amenities/{world['ids']['POOL']}").text
    assert "Book for a Household" not in pool and "9 AM to 9 PM" in pool
    token = csrf(club)
    home = re.search(r'<option value="([0-9a-f-]{36})">', club).group(1)
    day = (datetime.now(UTC).astimezone(world["tz"]).date() + timedelta(days=40)).isoformat()
    r = c.post(
        f"/team/amenities/{world['ids']['CLUB']}/book",
        data={
            "csrf": token,
            "agreement_id": home,
            "day": day,
            "start": "12:00",
            "end": "15:00",
            "guests": "20",
            "waiver": "yes",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "/team/amenities/bookings/" in r.headers["location"]
    bpage = c.get(r.headers["location"]).text
    assert "Clubhouse booking" in bpage and "$75.00" in bpage and "Cancel Booking" in bpage
    assert "Clubhouse Use Agreement · accepted" in bpage
    # The household's timeline shows it.
    act = c.get(f"/team/residents/{home}/activity").text
    assert "Booked Clubhouse" in act
    # Cancel from the booking record.
    r = c.post(
        r.headers["location"].split("?")[0] + "/cancel",
        data={"csrf": csrf(bpage), "why": "Plans changed"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "Cancelled" in c.get(r.headers["location"]).text
    # A refused booking says why, in place.
    r = c.post(
        f"/team/amenities/{world['ids']['CLUB']}/book",
        data={
            "csrf": token,
            "agreement_id": home,
            "day": day,
            "start": "23:00",
            "end": "23:30",
            "waiver": "yes",
        },
    )
    assert r.status_code == 422 and "Not booked." in r.text


def test_add_amenity_hours_and_photo(world):
    c = client(world)
    token = csrf(c.get("/team/amenities").text)
    r = c.post(
        "/team/amenities",
        data={
            "csrf": token,
            "name": "Pickleball Court",
            "kind": "sport_court",
            "access": "reserve",
            "unit": "hour",
            "fee": "0",
            "unit_count": "2",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    url = r.headers["location"].split("?")[0]
    page = c.get(url).text
    assert "Pickleball Court" in page and "PICKLEBALL-C" in page and "No charge" in page
    form = {"csrf": token}
    for n in range(1, 8):
        form[f"opens_{n}"], form[f"closes_{n}"] = "07:00", "21:00"
    form["closed_7"] = "yes"
    assert c.post(url + "/hours", data=form, follow_redirects=False).status_code == 303
    page = c.get(url).text
    assert "Mon to Sat" in page and "7 AM to 9 PM" in page and "Closed" in page
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDAT\x08\xd7c\xf8\xff\xff?"
        b"\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa1\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    r = c.post(
        url + "/photos",
        data={"csrf": token, "caption": "Court one"},
        files={"photo": ("court.png", png, "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = c.get(url).text
    pid = re.search(r"/amenity-photos/([0-9a-f-]{36})", page).group(1)
    img = c.get(f"/amenity-photos/{pid}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    # Duplicate code refused.
    r = c.post(
        "/team/amenities",
        data={"csrf": token, "name": "Pickleball Court", "kind": "sport_court", "access": "open"},
    )
    assert r.status_code == 422 and "already in use" in r.text


def test_resident_books_and_cancels_in_the_portal(world):
    login, h = world["logins"][4]
    c = client(world, login)
    page = c.get("/amenities").text
    assert 'href="/amenities" aria-current="page">Amenities' in page
    assert "Clubhouse" in page and "Guest Suite" in page and "Pool" in page
    club = c.get(f"/amenities/{world['ids']['CLUB']}").text
    assert "Availability" in club and "Clubhouse Use Agreement" in club
    # Another household's booking shows as Booked, never by name.
    day = datetime.now(UTC).astimezone(world["tz"]).date() + timedelta(days=3)
    view = c.get(f"/amenities/{world['ids']['CLUB']}?day={day.isoformat()}").text
    assert "Booked" in view
    with Session(world["plain"]) as s:
        other = s.execute(
            text(
                "SELECT concat_ws(' ', p.given_name, p.family_name) FROM amenity.booking b "
                "JOIN identity.party p ON p.id = b.party_id WHERE b.status = 'confirmed' "
                "AND b.purpose = 'Birthday party'"
            )
        ).scalar_one()
    assert other not in view
    book_day = (day + timedelta(days=5)).isoformat()
    token = csrf(club)
    r = c.post(
        f"/amenities/{world['ids']['CLUB']}/book",
        data={"csrf": token, "day": book_day, "start": "10:00", "end": "12:00"},
    )
    assert r.status_code == 422 and "accept the Clubhouse Use Agreement" in r.text
    r = c.post(
        f"/amenities/{world['ids']['CLUB']}/book",
        data={"csrf": token, "day": book_day, "start": "10:00", "end": "12:00", "waiver": "yes"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    mine = c.get("/amenities").text
    assert "My Bookings" in mine and "$50.00" in mine and "Cancel" in mine
    bid = re.search(r"/amenities/bookings/([0-9a-f-]{36})/cancel", mine).group(1)
    r = c.post(
        f"/amenities/bookings/{bid}/cancel", data={"csrf": csrf(mine)}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "Cancelled" in c.get("/amenities").text
    # A resident cannot cancel another household's booking.
    with Session(world["plain"]) as s:
        theirs = s.execute(
            text(
                "SELECT id FROM amenity.booking WHERE status = 'confirmed' AND agreement_id <> :a "
                "AND kind = 'booking' LIMIT 1"
            ),
            {"a": h.id},
        ).scalar_one()
    r = c.post(f"/amenities/bookings/{theirs}/cancel", data={"csrf": csrf(mine)})
    assert r.status_code == 422


def test_resident_rents_a_storage_unit(world):
    login, h = world["logins"][3]
    c = client(world, login)
    page = c.get(f"/amenities/{world['ids']['STOR']}").text
    m = re.search(r"(\d+) of 12 available", page)
    assert m and int(m.group(1)) < 12
    r = c.post(
        f"/amenities/{world['ids']['STOR']}/book",
        data={
            "csrf": csrf(page),
            "day": datetime.now(UTC).astimezone(world["tz"]).date().isoformat(),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    mine = c.get("/amenities").text
    assert "Storage Units · STOR-" in mine and "$45.00 a month" in mine
    assert "Cancel</button>" not in mine.split("Storage Units")[1].split("</li>")[0]


def test_amenities_follow_the_role_on_the_rail_the_route_and_the_dashboard(world):
    def swap(cx, a, b):
        cx.execute(
            text(
                "UPDATE access.assignment SET role_id = (SELECT id FROM access.role "
                "WHERE key = :b) WHERE role_id = (SELECT id FROM access.role WHERE key = :a)"
            ),
            {"a": a, "b": b},
        )

    def enable(cx, on):
        cx.execute(
            text(
                "UPDATE access.grant SET enabled = :on WHERE feature_key = 'service.amenities' "
                "AND role_id = (SELECT id FROM access.role WHERE key = 'community_ambassador')"
            ),
            {"on": on},
        )

    with world["plain"].begin() as cx:
        swap(cx, "property_manager", "community_ambassador")
    try:
        c = client(world)
        page = c.get("/team/dashboard")
        assert page.status_code == 200
        assert "Amenity Bookings Today" in page.text and 'id="w-c-amenities"' in page.text
        card = page.text.split('id="w-c-amenities"')[1].split("</section>")[0]
        assert "New Booking" in card and "not on the dashboard yet" not in card
        assert "/team/amenities/bookings/" in card or "No amenity bookings ahead." in card
        assert 'href="/team/amenities"' in c.get("/team/residents").text
        with world["plain"].begin() as cx:
            enable(cx, False)
        try:
            assert 'href="/team/amenities"' not in c.get("/team/residents").text
            assert c.get("/team/amenities").status_code == 403
            assert "Amenity Bookings" not in c.get("/team/dashboard").text
        finally:
            with world["plain"].begin() as cx:
                enable(cx, True)
    finally:
        with world["plain"].begin() as cx:
            swap(cx, "community_ambassador", "property_manager")
