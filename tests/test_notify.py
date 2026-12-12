"""The notification center (decision 0079): kinds and defaults, quiet hours, the inbox on
every door, settings, web push to RFC 8291, held deliveries released by run_due, the team's
log behind comms.notifications, and the API. Synthetic community only."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, TEST_URL, _recreate
from upp.ledger import ledger_engine
from upp.notify import catalog, webpush
from upp.notify import service as ns
from upp.notify.deliver import run_due
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_notify"
TEAM = "jordan@kingsbrook.example"
VENDOR = "sam@heatcool.example"


@pytest.fixture(scope="module")
def world(admin):
    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    with plain.begin() as c:
        # Jordan administers API access for these tests (the Principal role holds it).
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
    app.state.sender = None  # nothing leaves; deliveries are logged
    yield {
        "app": app,
        "plain": plain,
        "ledger": ledger,
        "prop": demo["property"],
        "residents": [login for login, _ in demo["logins"][2:5]],
        "homes": {login: h.id for login, h in demo["logins"]},
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def q(world, sql, **p):
    with world["plain"].connect() as c:
        return c.execute(text(sql), p).mappings().all()


def party_of(world, login):
    return q(world, "SELECT party_id FROM identity.user_account WHERE login = :l", l=login)[0][
        "party_id"
    ]


# Units ----------------------------------------------------------------------------------------


def test_every_kind_has_a_category_a_trace_and_fills_cleanly():
    categories = {k for k, _, _ in catalog.CATEGORIES} | {k for k, _, _ in catalog.LOCKED}
    for k in catalog.KINDS:
        assert k.category in categories, k.key
        assert k.key.startswith(k.category + "."), k.key
        assert k.trace, k.key
        if k.category in catalog.LOCKED_CATEGORIES:
            assert k.priority == "urgent" and k.purpose == "legal", k.key
            assert set(k.resident) == set(k.team) == set(catalog.CHANNELS), k.key
    assert ns._fill("{name}, {summary} by {due}", "Ana", {"summary": "the sink"}) == (
        "Ana, the sink by"
    )
    assert catalog.defaults(catalog.BY_KEY["service.received"], "resident") == ("push", "sms")
    assert catalog.defaults(catalog.BY_KEY["service.received"], "team") == ()


def test_quiet_hours_hold_over_midnight_and_a_pause_wins():
    tz = ZoneInfo("America/Detroit")
    st = {"quiet_start": time(21, 0), "quiet_end": time(8, 0), "quiet_days": [0, 1, 2, 3, 4, 5, 6]}
    # Wednesday 23:30 local: held until Thursday 08:00 local.
    now = datetime(2026, 12, 9, 23, 30, tzinfo=tz)
    assert ns._held_until(st, "team", tz, now) == datetime(2026, 12, 10, 8, 0, tzinfo=tz)
    # Thursday 06:00: still inside the night that began Wednesday.
    now = datetime(2026, 12, 10, 6, 0, tzinfo=tz)
    assert ns._held_until(st, "team", tz, now) == datetime(2026, 12, 10, 8, 0, tzinfo=tz)
    # Midday: nothing holds.
    assert ns._held_until(st, "team", tz, datetime(2026, 12, 10, 12, 0, tzinfo=tz)) is None
    # Weekdays only: Saturday night is free.
    weekdays = {**st, "quiet_days": [0, 1, 2, 3, 4]}
    assert ns._held_until(weekdays, "team", tz, datetime(2026, 12, 12, 23, 0, tzinfo=tz)) is None
    # A resident with no setting takes the default night; a team member does not.
    unset = {"quiet_start": None, "quiet_end": None, "quiet_days": None, "unset": True}
    late = datetime(2026, 12, 9, 22, 0, tzinfo=tz)
    assert ns._held_until(unset, "resident", tz, late) is not None
    assert ns._held_until(unset, "team", tz, late) is None
    # A pause holds everything until it ends.
    paused = {**unset, "paused_until": datetime(2026, 12, 10, 15, 0, tzinfo=UTC)}
    morning = datetime(2026, 12, 10, 9, 0, tzinfo=tz)  # 14:00 UTC, before the pause ends
    assert ns._held_until(paused, "team", tz, morning) == paused["paused_until"]


def test_web_push_encrypts_to_rfc_8291_and_signs_vapid():
    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = webpush.b64u(
        browser.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    )
    auth = webpush.b64u(b"\x01" * 16)
    body = webpush.encrypt(b'{"title":"Hi"}', p256dh, auth)
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_public = body[21 : 21 + idlen]
    cipher = body[21 + idlen :]
    assert idlen == 65 and rs == len(b'{"title":"Hi"}') + 1 + 16
    # Decrypt as the browser would (RFC 8291 §3).
    shared = browser.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    )
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"\x01" * 16,
        info=b"WebPush: info\x00" + webpush.unb64u(p256dh) + as_public,
    ).derive(shared)
    cek = HKDF(
        algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00"
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00"
    ).derive(ikm)
    assert AESGCM(cek).decrypt(nonce, cipher, None) == b'{"title":"Hi"}\x02'
    # VAPID (RFC 8292): an ES256 JWT for the push service's origin, with our public key.
    key = ec.derive_private_key(
        int.from_bytes(webpush.unb64u(webpush.new_private_key_b64u()), "big"), ec.SECP256R1()
    )
    headers = webpush.vapid_headers("https://push.example.net/send/abc", key, "mailto:ops@example")
    m = re.fullmatch(r"vapid t=([\w-]+\.[\w-]+\.[\w-]+), k=([\w-]+)", headers["Authorization"])
    assert m
    claims = json.loads(webpush.unb64u(m.group(1).split(".")[1]))
    assert claims["aud"] == "https://push.example.net" and claims["sub"] == "mailto:ops@example"
    assert claims["exp"] - int(datetime.now(UTC).timestamp()) <= 12 * 3600


# The flow --------------------------------------------------------------------------------------


def test_a_request_tells_the_resident_and_the_team_and_the_bell_counts(world):
    me = world["residents"][0]
    rc = client(world, me)
    before = len(
        q(world, "SELECT 1 FROM notify.notification WHERE party_id = :p", p=party_of(world, me))
    )
    page = rc.get("/requests/new?kind=routine_maintenance").text
    r = rc.post(
        "/requests/new",
        data={
            "csrf": csrf(page),
            "kind": "routine_maintenance",
            "their_words": "The porch light is out.",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    mine = q(
        world,
        "SELECT n.*, (SELECT string_agg(d.channel || ':' || d.status, ' ' ORDER BY d.channel) "
        "FROM notify.delivery d WHERE d.notification_id = n.id) AS carried "
        "FROM notify.notification n WHERE party_id = :p ORDER BY created_at DESC",
        p=party_of(world, me),
    )
    assert len(mine) == before + 1
    got = mine[0]
    assert got["kind"] == "service.received" and "porch light" in got["title"]
    assert got["href"].startswith("/requests/")
    # Outside channels were chosen from the catalog defaults: push and text for a resident.
    # With no device and no sender they are logged, or held for the resident's night.
    assert got["carried"] and set(c.split(":")[0] for c in got["carried"].split()) == {
        "push",
        "sms",
    }
    # Jordan, who holds Edit on service.requests at the property, hears of the new request.
    team = q(
        world,
        "SELECT title FROM notify.notification WHERE party_id = :p "
        "AND kind = 'service.new_at_property' "
        "ORDER BY created_at DESC LIMIT 1",
        p=party_of(world, TEAM),
    )
    assert team and "porch light" in team[0]["title"]
    # The bell on each door shows the count; the resident's page lists the item.
    home = rc.get("/").text
    assert 'class="bell has"' in home and 'class="badge"' in home
    inbox = rc.get("/notifications").text
    assert "porch light" in inbox and "The porch light" not in inbox.split("<h1")[0]
    console = client(world).get("/team").text
    assert '<details class="bell has">' in console and "porch light" in console


def test_responding_updates_the_resident_and_opening_marks_it_read(world):
    me = world["residents"][0]
    tc = client(world)
    (issue,) = q(
        world,
        "SELECT id FROM service.service_issue WHERE summary LIKE 'The porch light%' LIMIT 1",
    )
    page = tc.get(f"/team/requests/{issue['id']}").text
    r = tc.post(
        f"/team/requests/{issue['id']}/respond",
        data={"csrf": csrf(page), "note": "Our technician will be by this afternoon."},
        follow_redirects=False,
    )
    assert r.status_code == 303
    rc = client(world, me)
    (n,) = q(
        world,
        "SELECT id, read_at FROM notify.notification WHERE party_id = :p "
        "AND kind = 'service.responded' "
        "ORDER BY created_at DESC LIMIT 1",
        p=party_of(world, me),
    )
    assert n["read_at"] is None
    opened = rc.get(f"/notifications/open/{n['id']}", follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == f"/requests/{issue['id']}"
    (n2,) = q(world, "SELECT read_at FROM notify.notification WHERE id = :i", i=n["id"])
    assert n2["read_at"] is not None
    # Done, save and undo move only the person's own states.
    page = rc.get("/notifications?show=all").text
    token = csrf(page)
    assert (
        rc.post(
            f"/notifications/{n['id']}/save", data={"csrf": token}, follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        rc.post(
            f"/notifications/{n['id']}/done", data={"csrf": token}, follow_redirects=False
        ).status_code
        == 303
    )
    (n3,) = q(world, "SELECT saved_at, done_at FROM notify.notification WHERE id = :i", i=n["id"])
    assert n3["saved_at"] is not None and n3["done_at"] is not None
    assert "this afternoon" in rc.get("/notifications?show=done").text
    # Nothing else about a notification ever changes.
    with world["plain"].begin() as c, pytest.raises(Exception, match="read, done and saved"):
        c.execute(text("UPDATE notify.notification SET title = 'x' WHERE id = :i"), {"i": n["id"]})


def test_another_resident_sees_none_of_it(world):
    other = world["residents"][1]
    rc = client(world, other)
    page = rc.get("/notifications?show=all").text
    assert "porch light" not in page and "this afternoon" not in page
    # And cannot mark it.
    (n,) = q(
        world,
        "SELECT id FROM notify.notification WHERE kind = 'service.responded' "
        "ORDER BY created_at DESC LIMIT 1",
    )
    token = csrf(page)
    r = rc.post(f"/notifications/{n['id']}/read", data={"csrf": token}, follow_redirects=False)
    assert r.status_code == 404


def test_settings_switch_channels_and_keep_security_on(world):
    me = world["residents"][0]
    rc = client(world, me)
    page = rc.get("/notifications/settings").text
    assert "Security" in page and 'name="on" value="security:email"' not in page
    assert 'name="on" value="service:sms" checked' in page
    token = csrf(page)
    r = rc.post(
        "/notifications/settings",
        data={
            "csrf": token,
            "on": ["service:push", "account:email"],
            "quiet": "on",
            "quiet_start": "22:00",
            "quiet_end": "07:00",
            "quiet_day": ["0", "1", "2", "3", "4", "5", "6"],
            "summary": "7",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "notify_saved" in r.headers["location"]
    page = rc.get("/notifications/settings").text
    assert 'name="on" value="service:sms" checked' not in page
    assert 'name="on" value="service:push" checked' in page
    assert 'value="22:00"' in page and 'name="summary"' in page
    (st,) = q(world, "SELECT * FROM notify.setting WHERE party_id = :p", p=party_of(world, me))
    assert st["quiet_start"] == time(22, 0) and st["summary_hour"] == 7
    # A bad schedule is refused with the reason, and the page keeps the person's choices.
    bad = rc.post(
        "/notifications/settings",
        data={
            "csrf": token,
            "quiet": "on",
            "quiet_start": "22:00",
            "quiet_end": "22:00",
            "quiet_day": "0",
        },
    )
    assert bad.status_code == 422 and "different time" in bad.text
    # The locked categories are not switchable, even by hand.
    with world["plain"].connect() as c, pytest.raises(ns.NotifyRefused):
        ns.set_preference(ns.Session(bind=c), party_of(world, me), "security", "email", False)


def test_push_devices_subscribe_and_unsubscribe(world):
    me = world["residents"][0]
    rc = client(world, me)
    page = rc.get("/notifications/settings").text
    token = csrf(page)
    key = rc.get("/notifications/push/key").json()
    assert "configured" in key
    sub = {
        "endpoint": "https://push.example.net/send/device-1",
        "keys": {
            "p256dh": webpush.b64u(b"\x04" + b"\x02" * 64),
            "auth": webpush.b64u(b"\x07" * 16),
        },
    }
    r = rc.post("/notifications/push", content=json.dumps(sub), headers={"X-CSRF": token})
    assert r.status_code == 200 and r.json()["ok"]
    sid = r.json()["id"]
    again = rc.post("/notifications/push", content=json.dumps(sub), headers={"X-CSRF": token})
    assert again.status_code == 200 and again.json()["id"] is None  # kept once
    assert (
        rc.post(
            "/notifications/push", content=json.dumps(sub), headers={"X-CSRF": "bad"}
        ).status_code
        == 403
    )
    bad = dict(sub, endpoint="http://insecure.example/x")
    assert (
        rc.post(
            "/notifications/push", content=json.dumps(bad), headers={"X-CSRF": token}
        ).status_code
        == 422
    )
    page = rc.get("/notifications/settings").text
    assert "push.example.net" not in page and "Remove" in page  # endpoints are never shown
    r = rc.post(f"/notifications/push/{sid}/remove", data={"csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    (row,) = q(
        world, "SELECT ended_at, ended_reason FROM notify.push_subscription WHERE id = :i", i=sid
    )
    assert row["ended_at"] is not None and row["ended_reason"] == "Removed by the person"


def test_run_due_releases_held_deliveries_and_logs_them(world):
    me = party_of(world, world["residents"][2])
    with world["plain"].begin() as c:
        nid = c.execute(
            text(
                "INSERT INTO notify.notification (party_id, property_id, kind, category, priority, "
                "title, body, language) VALUES (:p, :prop, 'service.received', 'service', "
                "'normal', "
                "'Held overnight', 'A test of the night.', 'en') RETURNING id"
            ),
            {"p": me, "prop": world["prop"]},
        ).scalar()
        c.execute(
            text(
                "INSERT INTO notify.delivery (notification_id, channel, status, reason, "
                "send_after) "
                "VALUES (:n, 'sms', 'held', 'Quiet hours', clock_timestamp() - interval '1 minute')"
            ),
            {"n": nid},
        )
    # The ledger writer (the command line) cannot send text: the row waits for the worker.
    out = run_due(world["plain"], None, datetime.now(UTC))
    assert out["released"] >= 1
    (waiting,) = q(world, "SELECT status FROM notify.delivery WHERE notification_id = :n", n=nid)
    assert waiting["status"] == "queued"
    # A team member's run (the console button) carries it with their reach.
    tc = client(world)
    out = run_due(world["plain"], None, datetime.now(UTC), token=tc.cookies["upp_session"])
    assert out["released"] >= 1
    rows = q(
        world,
        "SELECT channel, status, reason FROM notify.delivery WHERE notification_id = :n "
        "ORDER BY created_at",
        n=nid,
    )
    assert rows[0]["status"] == "skipped" and rows[0]["reason"].startswith("Carried")
    assert rows[-1]["status"] in ("logged", "sent", "suppressed", "failed")
    # A delivery row never moves backwards or disappears.
    with world["plain"].begin() as c, pytest.raises(Exception, match="moves on"):
        c.execute(
            text("UPDATE notify.delivery SET status = 'queued' WHERE notification_id = :n"),
            {"n": nid},
        )


def test_the_log_is_behind_comms_notifications(world):
    tc = client(world)
    page = tc.get("/team/notifications").text
    assert '<h1 class="serif">Notifications</h1>' in page
    assert "porch light" in page
    # The console button runs the release.
    r = tc.post("/team/notifications/run", data={"csrf": csrf(page)}, follow_redirects=False)
    assert r.status_code == 303 and "notify_run" in r.headers["location"]
    # A resident has no such page, and a vendor's bell opens their own inbox only.
    rc = client(world, world["residents"][0])
    assert rc.get("/team/notifications", follow_redirects=False).status_code in (303, 403, 404)
    vc = client(world, VENDOR)
    vendor_page = vc.get("/vendor").text
    assert 'class="bell' in vendor_page
    assert "porch light" not in vc.get("/notifications?show=all").text
    # The field app carries the bell too.
    field = tc.get("/field").text
    assert 'class="bell' in field


def test_the_api_serves_the_inbox_settings_and_log(world):
    tc = client(world)
    page = tc.get("/team/admin/api").text
    r = tc.post(
        "/team/admin/api",
        data={"csrf": csrf(page), "name": "Notify test", "preset": "all", "days": "30"},
    )
    token = re.search(r'aria-label="API token">(upp_[A-Za-z0-9_\-]+)<', r.text).group(1)
    api = TestClient(world["app"], base_url="https://testserver")
    api.headers["Authorization"] = f"Bearer {token}"
    listed = api.get("/api/v1/notifications?show=all")
    assert listed.status_code == 200, listed.text
    items = listed.json()["data"]
    assert any(i["kind"] == "service.new_at_property" for i in items)
    counts = api.get("/api/v1/notifications/counts").json()
    assert counts["open"] >= 1
    one = next(i for i in items if i["kind"] == "service.new_at_property")
    marked = api.post(f"/api/v1/notifications/{one['id']}/mark", json={"state": "read"})
    assert marked.status_code == 200 and marked.json()["read_at"]
    settings = api.get("/api/v1/notifications/settings").json()
    assert settings["door"] == "team"
    assert any(c["category"] == "security" and c["locked"] for c in settings["categories"])
    put = api.put(
        "/api/v1/notifications/settings",
        json={
            "quiet_start": "21:00",
            "quiet_end": "07:30",
            "quiet_days": [0, 1, 2, 3, 4],
            "choices": [{"category": "approvals", "channel": "push", "allowed": True}],
        },
    )
    assert put.status_code == 200, put.text
    assert put.json()["quiet_start"] == "21:00:00"
    grid = {c["category"]: c for c in put.json()["categories"]}
    assert grid["approvals"]["push"] is True
    refused = api.put(
        "/api/v1/notifications/settings",
        json={"choices": [{"category": "security", "channel": "sms", "allowed": False}]},
    )
    assert refused.status_code == 422
    log = api.get("/api/v1/notifications/log")
    assert log.status_code == 200 and any("porch light" in r["title"] for r in log.json()["data"])
    read_all = api.post("/api/v1/notifications/read-all")
    assert (
        read_all.status_code == 200
        and api.get("/api/v1/notifications/counts").json()["unread"] == 0
    )
    # The OpenAPI document names the right the log needs.
    doc = api.get("/api/v1/openapi.json").json()
    assert "comms.notifications" in doc["paths"]["/notifications/log"]["get"]["description"]


def test_a_co_lessee_taken_off_the_lease_is_no_longer_told(world):
    """A lessee whose place on the lease ended (team_households) gets no more notices (O1)."""
    from sqlalchemy.orm import Session

    from upp.identity.service import create_person

    agreement = world["homes"][world["residents"][0]]
    with Session(world["plain"]) as s:
        before = {r.party_id for r in ns.lessees(s, agreement)}
        gone = create_person(s, "Former", "Colessee")
        s.execute(
            text(
                "INSERT INTO agreement.agreement_party (agreement_id, party_id, role, valid) "
                "VALUES (:a, :p, 'lessee', daterange(current_date - 60, current_date - 1))"
            ),
            {"a": agreement, "p": gone},
        )
        after = {r.party_id for r in ns.lessees(s, agreement)}
        s.rollback()
    assert before and gone not in after and after == before
