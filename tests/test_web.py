"""The doors end to end (decision 0011): the team console and the resident portal over HTTP,
on the synthetic Kingsbrook, with row-level security deciding what each caller sees.

The tests run in order on one demonstration community, the way the flow runs at a
property: the team sends a lease, the resident signs it, the team welcomes them and bills
the month, the resident pays and asks for service, the team answers."""

from __future__ import annotations

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine, verify_chain
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

WEB_DB = "upp_test_web"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, WEB_DB, TEMPLATE)
    url = TEST_URL.set(database=WEB_DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, "ledger": ledger, **demo}
    plain.dispose()
    ledger.dispose()


def client(world, login: str | None = None) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    if login:
        r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
        assert r.status_code == 200, r.text
    return c


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


TEAM = "jordan@kingsbrook.example"


def resident(world, n: int):
    login, home = world["logins"][n]
    return login, home


def test_sign_in_sets_a_protected_cookie_and_strict_headers(world):
    c = client(world)
    page = c.get("/sign-in")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    r = c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}, follow_redirects=False)
    assert r.status_code == 303
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie


def test_a_wrong_password_gets_guidance_and_no_session(world):
    c = client(world)
    r = c.post("/sign-in", data={"login": TEAM, "password": "nope"})
    assert "didn't match" in r.text
    assert "upp_session" not in c.cookies


def test_each_caller_lands_at_their_own_door(world):
    team = client(world, TEAM)
    assert team.get("/").url.path == "/team"
    login, _ = resident(world, 0)
    home = client(world, login)
    assert home.get("/team").url.path == "/"
    assert client(world).get("/team").url.path == "/sign-in"


def test_a_form_without_its_token_or_from_another_site_is_refused(world):
    team = client(world, TEAM)
    assert team.post("/team/leases/send-all", data={}).status_code == 403
    page = team.get("/team")
    r = team.post(
        "/team/leases/send-all",
        data={"csrf": csrf(page.text)},
        headers={"origin": "https://elsewhere.example"},
    )
    assert r.status_code == 403


def test_today_puts_the_next_actions_first(world):
    page = client(world, TEAM).get("/team").text
    assert "Needs You Now" in page
    assert "ready to send for signature" in page
    assert "Welcome" in page  # three demonstration leases were signed today
    assert "Standard of the Day" in page


def test_the_team_sends_a_lease_and_the_resident_signs_it_from_home(world):
    login, home = resident(world, 0)
    team = client(world, TEAM)
    page = team.get(f"/team/residents/{home.id}")
    assert "Send The Lease For Signature" in page.text
    r = team.post(f"/team/residents/{home.id}/send-lease", data={"csrf": csrf(page.text)})
    assert "on its way" in r.text

    me = client(world, login)
    assert "Review and sign" in me.get("/").text
    lease = me.get("/lease")
    assert "Home Site Lease" in lease.text and "Home site rent" in lease.text
    sha = re.search(r'name="sha256" value="([0-9a-f]{64})"', lease.text).group(1)
    wrong = me.post(
        "/lease",
        data={"csrf": csrf(lease.text), "sha256": sha, "agree": "yes", "typed_name": "Not Me"},
    )
    assert "exactly as it appears" in wrong.text
    signed = me.post(
        "/lease",
        data={
            "csrf": csrf(lease.text),
            "sha256": sha,
            "agree": "yes",
            "typed_name": f"{home.given_name} {home.family_name}",
        },
    )
    assert "Welcome Home" in signed.text
    assert q(world, "SELECT status FROM agreement.agreement WHERE id = :a", a=home.id) == "active"
    assert "Review and sign" not in me.get("/").text


def test_the_team_is_asked_to_welcome_them_and_records_the_call(world):
    _, home = resident(world, 0)
    team = client(world, TEAM)
    today = team.get("/team")
    assert f"Welcome {home.given_name} {home.family_name}" in today.text
    r = team.post(
        f"/team/residents/{home.id}/welcome",
        data={"csrf": csrf(today.text), "moment": "lease_execution_call", "back": "/team"},
    )
    assert "call is on the record" in r.text


def test_billing_bills_only_signed_leases_and_never_twice(world):
    team = client(world, TEAM)
    page = team.get("/team/billing")
    month = re.search(r'name="month" value="([0-9-]+)"', page.text).group(1)
    team.post("/team/billing/run", data={"csrf": csrf(page.text), "month": month})
    team.post("/team/billing/run", data={"csrf": csrf(page.text), "month": month})
    billed = q(
        world,
        "SELECT count(DISTINCT agreement_id) FROM ledger.charge WHERE lower(period) >= :m",
        m=date.fromisoformat(month),
    )
    active = q(world, "SELECT count(*) FROM agreement.agreement WHERE status = 'active'")
    assert billed == active == 4
    with world["ledger"].connect() as c:
        assert verify_chain(c) == []


def test_paying_is_two_taps_from_home_and_clears_the_balance(world):
    login, home = resident(world, 0)
    me = client(world, login)
    front = me.get("/").text
    assert 'href="/pay"' in front  # tap one
    pay = me.get("/pay")
    assert "Demonstration" in pay.text or "demonstration" in pay.text
    amount = re.search(r'name="amount" value="([0-9.]+)"', pay.text).group(1)
    r = me.post("/pay", data={"csrf": csrf(pay.text), "amount": amount})  # tap two
    assert "Thank you" in r.text
    assert "all paid up" in r.text


def test_a_service_request_starts_its_clock_and_the_answer_reaches_home(world):
    login, home = resident(world, 0)
    me = client(world, login)
    assert 'href="/requests/new"' in me.get("/").text
    form = me.get("/requests/new")
    r = me.post(
        "/requests/new",
        data={
            "csrf": csrf(form.text),
            "kind": "routine_maintenance",
            "their_words": "The back step is loose.\nIt wobbles when I step on it.",
        },
    )
    assert "we'll be in touch by" in r.text
    issue = r.url.path.rsplit("/", 1)[1]

    team = client(world, TEAM)
    queue = team.get("/team/requests").text
    assert "The back step is loose" in queue
    detail = team.get(f"/team/requests/{issue}")
    assert "It wobbles when I step on it" in detail.text
    team.post(
        f"/team/requests/{issue}/respond",
        data={"csrf": csrf(detail.text), "note": "Sam will fix the step tomorrow at 10."},
    )
    assert "Sam will fix the step tomorrow at 10." in me.get(f"/requests/{issue}").text


def test_a_resident_cannot_open_a_neighbours_request_or_lease(world):
    login, _ = resident(world, 1)
    neighbour = client(world, login)
    issue = q(world, "SELECT id FROM service.service_issue WHERE summary LIKE 'The back step%'")
    assert neighbour.get(f"/requests/{issue}").status_code == 404
    _, other = resident(world, 0)
    assert neighbour.get(f"/team/residents/{other.id}").url.path == "/"


def test_the_resident_screens_never_show_back_end_words(world):
    for n in (0, 1):  # a draft lease and one waiting for signature
        login, _ = resident(world, n)
        me = client(world, login)
        for path in ("/", "/pay", "/requests", "/requests/new", "/account", "/lease"):
            body = re.sub(r"<[^>]+>", " ", me.get(path).text).lower()
            for word in ("tenant", "work order", "past due", "delinquent", "management", "!"):
                assert word not in body, (path, word)
            assert not re.search(r"\blots?\b", body), (path, "lot")


def test_sign_out_ends_the_session(world):
    login, _ = resident(world, 2)
    me = client(world, login)
    account = me.get("/account")
    r = me.post("/sign-out", data={"csrf": csrf(account.text)})
    assert r.url.path == "/sign-in"
    assert me.get("/").url.path == "/sign-in"
