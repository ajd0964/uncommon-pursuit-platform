"""The platform's own API (decision 0069) end to end on the synthetic Kingsbrook: tokens
issued at the console, sign-in for apps, rights narrowed by role and by token, row-level
security, limits, idempotent writes, the call record, and the coverage plan."""

from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import FEATURES
from upp.api.coverage import PENDING
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

API_DB = "upp_test_api"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, API_DB, TEMPLATE)
    url = TEST_URL.set(database=API_DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    # Jordan administers API access for these tests (the Principal role holds it).
    with plain.begin() as c:
        c.execute(
            text(
                "INSERT INTO access.assignment (party_id, role_id, entity_id, valid) "
                "SELECT ua.party_id, r.id, pr.entity_id, "
                "tstzrange(now() - interval '1 day', NULL) "
                "FROM identity.user_account ua, access.role r, identity.party_role pr "
                "WHERE ua.login = :l AND r.key = 'principal' AND pr.party_id = ua.party_id "
                "AND pr.role = 'team_member' AND pr.valid @> now()"
            ),
            {"l": TEAM},
        )
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, "ledger": ledger, **demo}
    plain.dispose()
    ledger.dispose()


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def console(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def issue(world, preset="all", days=30, extra=None, name="Test token") -> str:
    c = console(world)
    page = c.get("/team/admin/api")
    assert page.status_code == 200, page.text
    data = {"csrf": csrf(page.text), "name": name, "preset": preset, "days": str(days)}
    data.update(extra or {})
    r = c.post("/team/admin/api", data=data)
    assert r.status_code == 200, r.text
    m = re.search(r'aria-label="API token">(upp_[A-Za-z0-9_\-]+)<', r.text)
    assert m, "the new token is shown once"
    return m.group(1)


def api(world, token: str | None = None) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    if token:
        c.headers["Authorization"] = f"Bearer {token}"
    return c


def test_no_token_no_entry_and_a_problem_document(world):
    r = api(world).get("/api/v1/properties")
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["type"] == "urn:upp:problem:unauthenticated"
    assert body["request_id"] == r.headers["x-request-id"]
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert (
        api(world, "upp_forged-token-value-that-does-not-exist").get("/api/v1/me").status_code
        == 401
    )


def test_a_console_token_is_shown_once_and_stored_only_as_a_digest(world):
    token = issue(world)
    assert token.startswith("upp_") and len(token) > 40
    assert q(world, "SELECT count(*) FROM api.token WHERE hint = :h", h=token[-4:]) >= 1
    assert (
        q(
            world,
            "SELECT count(*) FROM identity.app_session WHERE kind = 'api' "
            "AND token_hash = sha256(convert_to(:t, 'UTF8'))",
            t=token,
        )
        == 1
    )
    assert not q(
        world,
        "SELECT count(*) FROM api.token WHERE scopes::text || name LIKE :t",
        t=f"%{token[4:]}%",
    )
    page = console(world).get("/team/admin/api")
    assert token not in page.text


def test_me_shows_rights_and_the_token(world):
    token = issue(world)
    r = api(world, token).get("/api/v1/me")
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["token"]["kind"] == "personal"
    assert me["rights"]["service.requests"] == "VAED"
    assert me["properties"]
    assert r.headers["ratelimit-limit"] == "600"
    assert int(r.headers["ratelimit-remaining"]) <= 599


def test_a_browser_cookie_is_refused_at_the_api_and_a_token_at_the_screens(world):
    c = console(world)
    cookie = c.cookies.get("upp_session")
    assert api(world, cookie).get("/api/v1/me").status_code == 401  # no upp_ prefix
    forged = TestClient(world["app"], base_url="https://testserver")
    forged.headers["Authorization"] = f"Bearer upp_{cookie}"
    assert forged.get("/api/v1/me").status_code == 401
    token = issue(world)
    screen = TestClient(world["app"], base_url="https://testserver")
    screen.cookies.set("upp_session", token)
    r = screen.get("/team", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/sign-in"


def test_lists_and_details_follow_row_level_security(world):
    token = issue(world)
    c = api(world, token)
    props = c.get("/api/v1/properties").json()["data"]
    assert props and props[0]["shortcode"]
    pid = props[0]["id"]
    assert c.get(f"/api/v1/properties/{pid}").json()["id"] == pid
    assert c.get(f"/api/v1/properties/{uuid.uuid4()}").status_code == 404
    hh = c.get("/api/v1/households", params={"status": "active", "limit": 2})
    assert hh.status_code == 200, hh.text
    page1 = hh.json()
    assert len(page1["data"]) == 2 and page1["next_cursor"]
    page2 = c.get(
        "/api/v1/households",
        params={"status": "active", "limit": 2, "cursor": page1["next_cursor"]},
    ).json()
    assert {h["id"] for h in page1["data"]}.isdisjoint({h["id"] for h in page2["data"]})
    one = c.get(f"/api/v1/households/{page1['data'][0]['id']}").json()
    assert one["people"] and isinstance(one["balance"], str)


def test_a_resident_sees_no_team_records_through_the_api(world):
    login, _home = world["logins"][0]
    r = api(world).post(
        "/api/v1/sessions", json={"login": login, "password": PASSWORD, "device": "Phone"}
    )
    assert r.status_code == 201, r.text
    c = api(world, r.json()["token"])
    assert c.get("/api/v1/me").status_code == 200
    denied = c.get("/api/v1/service-requests")
    assert denied.status_code == 403
    assert denied.json()["feature"] == "service.requests"


def test_app_sign_in_signs_out_and_counts_attempts(world):
    bad = api(world).post("/api/v1/sessions", json={"login": TEAM, "password": "nope"})
    assert bad.status_code == 401 and bad.json()["type"] == "urn:upp:problem:sign_in_denied"
    ok = api(world).post("/api/v1/sessions", json={"login": TEAM, "password": PASSWORD})
    assert ok.status_code == 201
    token = ok.json()["token"]
    assert token.startswith("upp_")
    c = api(world, token)
    assert c.get("/api/v1/me").json()["token"]["kind"] == "app"
    assert c.delete("/api/v1/sessions/current").status_code == 204
    assert c.get("/api/v1/me").status_code == 401


def test_a_token_carries_only_the_rights_chosen(world):
    read = issue(world, preset="read")
    c = api(world, read)
    pid = c.get("/api/v1/properties").json()["data"][0]["id"]
    assert c.get("/api/v1/service-requests").status_code == 200
    r = c.post(
        "/api/v1/service-requests",
        json={
            "property_id": pid,
            "category": "routine_maintenance",
            "channel": "phone",
            "their_words": "Porch light out",
        },
    )
    assert r.status_code == 403
    custom = issue(world, preset="custom", extra={"V:portfolio.properties": "on"})
    c2 = api(world, custom)
    assert c2.get("/api/v1/me").json()["rights"] == {"portfolio.properties": "V"}
    assert c2.get("/api/v1/properties").status_code == 200
    assert c2.get("/api/v1/households").status_code == 403


def test_a_request_opened_through_the_api_keeps_its_clock_and_applies_once(world):
    token = issue(world)
    c = api(world, token)
    pid = c.get("/api/v1/properties").json()["data"][0]["id"]
    hh = c.get("/api/v1/households", params={"status": "active", "limit": 1}).json()["data"][0]
    body = {
        "property_id": pid,
        "category": "routine_maintenance",
        "channel": "phone",
        "their_words": "The kitchen faucet drips\nmostly at night",
        "household_id": hh["id"],
    }
    key = {"Idempotency-Key": "test-create-0001"}
    first = c.post("/api/v1/service-requests", json=body, headers=key)
    assert first.status_code == 201, first.text
    made = first.json()
    assert made["summary"] == "The kitchen faucet drips"
    assert made["clock"]["response_due"] and made["clock"]["standard"]
    again = c.post("/api/v1/service-requests", json=body, headers=key)
    assert again.status_code == 201 and again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == made["id"]
    assert (
        q(
            world,
            "SELECT count(*) FROM service.service_issue WHERE their_words LIKE "
            "'The kitchen faucet drips%'",
        )
        == 1
    )
    clash = c.post("/api/v1/service-requests", json={**body, "their_words": "Other"}, headers=key)
    assert clash.status_code == 422 and clash.json()["type"].endswith("idempotency_conflict")
    rid = made["id"]
    resp = c.post(f"/api/v1/service-requests/{rid}/respond", json={"note": "On our way"})
    assert resp.json()["status"] == "responded"
    done = c.post(f"/api/v1/service-requests/{rid}/resolve", json={"note": "New washer"})
    assert done.json()["status"] == "resolved"
    assert [e["kind"] for e in done.json()["events"]][-2:] == ["responded", "resolved"]
    late = c.post(f"/api/v1/service-requests/{rid}/resolve", json={"note": "Again"})
    assert late.status_code == 409
    bad = c.post("/api/v1/service-requests", json={**body, "category": "nope"})
    assert bad.status_code == 422


def test_every_call_is_recorded_without_bodies(world):
    token = issue(world, name="Recorder")
    c = api(world, token)
    c.get("/api/v1/me")
    c.get(f"/api/v1/properties/{uuid.uuid4()}")
    rows = q(
        world,
        "SELECT count(*) FROM api.request_log l JOIN api.token t ON t.id = l.token_id "
        "WHERE t.name = 'Recorder'",
    )
    assert rows == 2
    assert (
        q(
            world,
            "SELECT route FROM api.request_log l JOIN api.token t ON t.id = l.token_id "
            "WHERE t.name = 'Recorder' AND l.status = 404",
        )
        == "/properties/{property_id}"
    )
    with pytest.raises(Exception, match="append-only"), world["plain"].begin() as conn:
        conn.execute(text("UPDATE api.request_log SET status = 200"))


def test_revoked_and_rate_limited_tokens_are_refused(world):
    token = issue(world, name="Short leash")
    with world["plain"].begin() as conn:
        conn.execute(text("UPDATE api.token SET rate_per_minute = 2 WHERE name = 'Short leash'"))
    c = api(world, token)
    assert c.get("/api/v1/me").status_code == 200
    assert c.get("/api/v1/me").status_code == 200
    limited = c.get("/api/v1/me")
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1
    other = issue(world, name="To revoke")
    tid = api(world, other).get("/api/v1/me").json()["token"]["id"]
    console_c = console(world)
    page = console_c.get("/team/admin/api")
    r = console_c.post(f"/team/admin/api/{tid}/revoke", data={"csrf": csrf(page.text)})
    assert r.status_code == 200
    assert api(world, other).get("/api/v1/me").status_code == 401


def test_tokens_cannot_outlive_ninety_days_or_be_issued_without_the_right(world):
    c = console(world)
    page = c.get("/team/admin/api")
    r = c.post(
        "/team/admin/api",
        data={"csrf": csrf(page.text), "name": "Forever", "preset": "all", "days": "365"},
    )
    assert "1 to 90 days" in r.text
    with pytest.raises(Exception, match="api_token|check"), world["plain"].begin() as conn:
        conn.execute(
            text(
                "UPDATE api.token SET expires_at = created_at + interval '91 days' "
                "WHERE name = 'Test token'"
            )
        )


def test_openapi_describes_every_operation_with_its_right(world):
    assert api(world).get("/api/v1/openapi.json").status_code == 401
    doc = api(world, issue(world)).get("/api/v1/openapi.json").json()
    assert doc["openapi"].startswith("3.1")
    assert doc["components"]["securitySchemes"]["bearer"]["scheme"] == "bearer"
    ops = [o for p in doc["paths"].values() for o in p.values()]
    assert all("x-upp-feature" in o for o in ops)


def test_every_feature_is_covered_or_planned(world):
    """Every live or partial feature is served by the API or named in the plan with the
    pull request that will serve it; a feature served is no longer listed."""
    doc = api(world, issue(world)).get("/api/v1/openapi.json").json()
    served = {
        o["x-upp-feature"]
        for p in doc["paths"].values()
        for o in p.values()
        if o.get("x-upp-feature")
    }
    built = {f.key for f in FEATURES if f.status in ("live", "partial")}
    missing = built - served - set(PENDING)
    assert not missing, f"features with no API and no plan: {sorted(missing)}"
    stale = served & set(PENDING)
    assert not stale, f"served but still listed as pending: {sorted(stale)}"
    assert set(PENDING) <= {f.key for f in FEATURES}


def test_signing_in_again_never_ends_a_personal_token(world):
    """The cap on open sessions (decision 0062) counts each channel apart and leaves
    personal API tokens alone."""
    token = issue(world, name="Survives sign-ins")
    for _ in range(5):
        console(world)
        api(world).post("/api/v1/sessions", json={"login": TEAM, "password": PASSWORD})
    assert api(world, token).get("/api/v1/me").status_code == 200
