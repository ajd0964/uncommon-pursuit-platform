"""Front desk (decision 0041): packages with the 30-minute notice and the 48-hour follow-up,
guest passes and check-in with the household told, the shift log, and the resident's
Packages and Guests page. Synthetic community only."""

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
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build


def _local_today() -> date:
    """The demonstration community's own day (America/Detroit): the platform dates entries
    by the property's local day, not the machine's UTC date."""
    return datetime.now(ZoneInfo("America/Detroit")).date()


DB = "upp_test_frontdesk"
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
        "homes": [h.id for _, h in result["logins"]],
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


def test_desk_shows_packages_with_their_clocks(world):
    c = client(world)
    page = c.get("/team/front-desk").text
    assert '<h1 class="serif">Front Desk</h1>' in page
    assert (
        'href="/team/front-desk" aria-current="page">Front Desk<span class="count">3</span>' in page
    )
    # The Amazon box came 50 minutes ago and nobody was told: past the D02 §06 30 minutes.
    assert "Past 30 min" in page and "Tell Now" in page
    # The envelope has waited three days: the 48-hour follow-up is due.
    assert "Send Follow-Up" in page
    assert "Perishable" in page
    # Call, Text and Email on every household shown.
    assert page.count(">Call<") >= 3 and page.count(">Email<") >= 3
    assert "Left the Desk" in page and "R. Household member" in page


def test_logging_a_package_tells_the_household_once(world):
    c = client(world)
    token = csrf(c.get("/team/front-desk").text)
    home = world["homes"][3]
    r = c.post(
        "/team/front-desk/packages",
        data={"csrf": token, "agreement_id": str(home), "carrier": "ups",
              "held_at": "Office shelf C", "tracking": "1Z999", "notify": "yes"},
        follow_redirects=False,
    )  # fmt: skip
    assert r.status_code == 303 and "done=package_" in r.headers["location"]
    (pkg,) = q(
        world,
        "SELECT id, notified_at FROM frontdesk.package WHERE tracking = '1Z999'",
    )
    assert pkg.notified_at is not None
    sent = q(
        world,
        "SELECT body FROM comms.message WHERE agreement_id = :a AND body LIKE "
        "'%A package arrived for you from UPS. It is waiting at Office shelf C.%'",
        a=home,
    )
    assert sent
    again = c.post(f"/team/front-desk/packages/{pkg.id}/notify", data={"csrf": token})
    assert again.status_code == 422 and "already told" in again.text


def test_follow_up_and_closing(world):
    c = client(world)
    token = csrf(c.get("/team/front-desk").text)
    (env,) = q(world, "SELECT id FROM frontdesk.package WHERE description = 'Padded envelope'")
    assert c.post(f"/team/front-desk/packages/{env.id}/follow-up", data={"csrf": token},
                  follow_redirects=False).status_code == 303  # fmt: skip
    twice = c.post(f"/team/front-desk/packages/{env.id}/follow-up", data={"csrf": token})
    assert twice.status_code == 422 and "already followed up" in twice.text
    no_name = c.post(f"/team/front-desk/packages/{env.id}/close",
                     data={"csrf": token, "outcome": "picked_up"})  # fmt: skip
    assert no_name.status_code == 422 and "name of the person" in no_name.text
    ok = c.post(f"/team/front-desk/packages/{env.id}/close",
                data={"csrf": token, "outcome": "picked_up", "handed_to": "Demo Resident"},
                follow_redirects=False)  # fmt: skip
    assert ok.status_code == 303
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="already left"):
        s.execute(text("UPDATE frontdesk.package SET held_at = 'x' WHERE id = :i"), {"i": env.id})
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="never deleted"):
        s.execute(text("DELETE FROM frontdesk.package WHERE id = :i"), {"i": env.id})


def test_guest_pass_check_in_announces_and_logs(world):
    c = client(world)
    page = c.get("/team/front-desk?tab=guests").text
    assert "Demo Guest Avery" in page and "Demo Visitor Kim" in page
    # The caregiver's pass runs Mon, Wed, Fri only.
    caregiver_today = _local_today().isoweekday() in (1, 3, 5)
    assert ("Demo Caregiver Lee" in page) == caregiver_today
    assert "Demo Plumbing Co." not in page  # starts tomorrow
    token = csrf(page)
    bad = c.post("/team/front-desk/check-in", data={"csrf": token, "code": "000000"})
    assert bad.status_code == 422 and "No pass has that code" in bad.text
    soon = c.post("/team/front-desk/check-in", data={"csrf": token, "code": "485144"})
    assert soon.status_code == 422 and "not good today" in soon.text
    r = c.post("/team/front-desk/check-in", data={"csrf": token, "code": "482910"},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    (v,) = q(world, "SELECT id, announced_at, pass_id FROM frontdesk.visit "
                    "WHERE guest_name = 'Demo Guest Avery'")  # fmt: skip
    assert v.announced_at is not None and v.pass_id is not None
    assert q(world, "SELECT 1 FROM comms.message WHERE body = 'Demo Guest Avery is here to "
                    "see you.'")  # fmt: skip
    assert q(world, "SELECT 1 FROM frontdesk.shift_entry WHERE kind = 'visitor' AND visit_id "
                    "= :v", v=v.id)  # fmt: skip
    walk = c.post(
        "/team/front-desk/check-in",
        data={"csrf": token, "agreement_id": str(world["homes"][4]),
              "guest_name": "Demo Walk-Up", "kind": "delivery"},
        follow_redirects=False,
    )  # fmt: skip
    assert walk.status_code == 303
    out = c.post(f"/team/front-desk/visits/{v.id}/out", data={"csrf": token},
                 follow_redirects=False)  # fmt: skip
    assert out.status_code == 303


def test_team_registers_and_withdraws_a_pass(world):
    c = client(world)
    token = csrf(c.get("/team/front-desk?tab=guests").text)
    today = _local_today()
    past = c.post(
        "/team/front-desk/passes",
        data={"csrf": token, "agreement_id": str(world["homes"][2]), "guest_name": "X",
              "kind": "guest", "starts_on": (today - timedelta(days=1)).isoformat()},
    )  # fmt: skip
    assert past.status_code == 422 and "cannot start in the past" in past.text
    r = c.post(
        "/team/front-desk/passes",
        data={"csrf": token, "agreement_id": str(world["homes"][2]),
              "guest_name": "Demo Weekend Guest", "kind": "guest",
              "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=9)).isoformat()},
        follow_redirects=False,
    )  # fmt: skip
    assert r.status_code == 303
    (p,) = q(world, "SELECT id, code FROM frontdesk.guest_pass WHERE guest_name = "
                    "'Demo Weekend Guest'")  # fmt: skip
    assert re.fullmatch(r"\d{6}", p.code)
    w = c.post(f"/team/front-desk/passes/{p.id}/withdraw", data={"csrf": token},
               follow_redirects=False)  # fmt: skip
    assert w.status_code == 303
    gone = c.post("/team/front-desk/check-in", data={"csrf": token, "code": p.code})
    assert gone.status_code == 422 and "was withdrawn" in gone.text


def test_shift_log_is_append_only(world):
    c = client(world)
    page = c.get("/team/front-desk?tab=log").text
    assert "Waived the guest parking fee" in page
    r = c.post("/team/front-desk/log",
               data={"csrf": csrf(page), "kind": "incident", "body": "Gate arm stuck open."},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    with Session(world["plain"]) as s, pytest.raises(DBAPIError):
        s.execute(text("UPDATE frontdesk.shift_entry SET body = 'x'"))


def test_resident_sees_own_packages_and_guests_only(world):
    me = world["logins"][2]  # the household with the untold Amazon box and Avery's pass
    c = client(world, me)
    page = c.get("/packages").text
    assert "<h1>Packages and Guests</h1>" in page
    assert "Medium box" in page and "Meal kit" not in page
    assert "Demo Guest Avery" in page and "Demo Caregiver Lee" not in page
    token = csrf(page)
    (box,) = q(world, "SELECT id FROM frontdesk.package WHERE description = 'Medium box'")
    (kit,) = q(world, "SELECT id FROM frontdesk.package WHERE description = 'Meal kit'")
    ok = c.post(f"/packages/{box.id}/door", data={"csrf": token}, follow_redirects=False)
    assert ok.status_code == 303
    assert "We're on it." in c.get("/packages").text
    theirs = c.post(f"/packages/{kit.id}/door", data={"csrf": token})
    assert theirs.status_code == 422
    team = client(world).get("/team/front-desk").text
    assert "Bring to door" in team
    r = c.post("/guests", data={"csrf": token, "guest_name": "Demo Resident Guest",
                                "kind": "guest", "starts_on": _local_today().isoformat()},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert "Demo Resident Guest" in c.get("/packages").text


def test_resident_cannot_write_a_pass_for_another_household(world):
    from upp.identity.service import sign_in
    from upp.web.core import transaction

    with Session(world["plain"]) as s:
        token = sign_in(s, world["logins"][2], PASSWORD).session_token
        s.commit()
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        transaction(world["plain"], "upp_app", token) as s,
    ):
        s.execute(
            text(
                "INSERT INTO frontdesk.guest_pass (property_id, agreement_id, guest_name, kind, "
                "starts_on, ends_on, code, registered_by_party) VALUES (:p, :a, 'X', 'guest', "
                "current_date, current_date, '123456', governance.actor_party())"
            ),
            {"p": world["prop"], "a": world["homes"][3]},
        )
