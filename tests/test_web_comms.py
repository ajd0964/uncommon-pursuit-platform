"""Review pass PR G (decision 0032): texts, calls and email from the household record, logged
both directions; broadcasts; opt-outs by person, purpose and channel; SMS STOP; the
provider's webhooks. Synthetic communities only; no message leaves the test."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.comms.providers import Sender, TwilioSendGrid, e164, twilio_signature
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_comms"
TEAM = "jordan@kingsbrook.example"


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


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def rows(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).mappings().all()


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


_numbers = iter(range(9000, 9999))


def household(world, *, email=True):
    """A household whose first lessee has no messages yet, given a mobile number nobody
    else holds (the demo reuses numbers across people)."""
    h = dict(
        rows(
            world,
            "SELECT a.id AS agreement_id, ap.party_id FROM agreement.agreement a "
            "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
            "WHERE a.status IN ('active', 'draft') AND (:e = EXISTS (SELECT 1 FROM "
            "identity.contact_point e WHERE e.party_id = ap.party_id AND e.channel = 'email')) "
            "AND NOT EXISTS (SELECT 1 FROM comms.message m WHERE m.party_id = ap.party_id) "
            "AND NOT EXISTS (SELECT 1 FROM identity.consent k WHERE k.party_id = ap.party_id) "
            "ORDER BY a.id LIMIT 1",
            e=email,
        )[0]
    )
    h["mobile"] = f"(313) 555-{next(_numbers)}"
    with world["plain"].begin() as c:
        for ch in ("sms", "voice"):
            c.execute(
                text(
                    "INSERT INTO identity.contact_point (party_id, channel, value) "
                    "VALUES (:p, CAST(:c AS identity.channel), :v)"
                ),
                {"p": h["party_id"], "c": ch, "v": h["mobile"]},
            )
    return h


def post(c, url, **data):
    t = csrf(c.get(url.split("/message")[0].split("/call")[0].split("/preference")[0]).text)
    return c.post(url, data={"csrf": t, **data}, follow_redirects=False)


def test_e164_and_signature_match_twilio_docs_example():
    assert e164("(313) 555-0101") == "+13135550101"
    # The worked example on twilio.com/docs/usage/security (read 2026-12-08).
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675310",
        "Digits": "1234",
        "From": "+14158675310",
        "To": "+18005551212",
    }
    assert (
        twilio_signature("12345", "https://example.com/myapp.php?foo=1&bar=2", params)
        == "L/OH5YylLD5NRKLltdqwSvS0BnU="
    )


def test_a_text_is_logged_on_the_record_and_the_timeline(world):
    c = client(world)
    h = household(world)
    url = f"/team/residents/{h['agreement_id']}"
    page = c.get(url).text
    assert 'id="messages"' in page and "Messaging keys are not set yet" in page
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="sms",
        purpose="account",
        body="Your water will be off Tuesday 9 to 11.",
    )
    assert r.headers["location"].endswith("done=message_logged")
    m = rows(world, "SELECT * FROM comms.message WHERE party_id = :p", p=h["party_id"])[0]
    assert m["status"] == "logged" and m["direction"] == "out" and m["to_value"] == h["mobile"]
    assert "Logged, not sent" in c.get(url).text
    tl = c.get(url + "/activity?show=communication").text
    assert "Text to" in tl and "water will be off" in tl
    # An email needs a subject; an empty message is refused.
    assert (
        post(c, url + "/message", person=str(h["party_id"]), channel="email", body="Hello")
        .headers["location"]
        .split("#")[0]
        .endswith("message_subject")
    )
    assert (
        post(c, url + "/message", person=str(h["party_id"]), channel="sms", body="  ")
        .headers["location"]
        .split("#")[0]
        .endswith("message_empty")
    )


def test_opt_out_suppresses_but_a_required_notice_still_goes(world):
    c = client(world)
    h = household(world)
    url = f"/team/residents/{h['agreement_id']}"
    r = post(
        c,
        url + "/preference",
        person=str(h["party_id"]),
        purpose="account",
        channel="sms",
        allowed="no",
    )
    assert r.headers["location"].split("#")[0].endswith("done=preference_saved")
    assert "1 opted out" in c.get(url).text
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="sms",
        purpose="account",
        body="Reminder: rent is due.",
    )
    assert r.headers["location"].endswith("done=message_suppressed")
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="sms",
        purpose="legal",
        body="Notice required by your lease.",
    )
    assert r.headers["location"].endswith("done=message_logged")
    got = rows(
        world,
        "SELECT purpose, status, status_reason FROM comms.message WHERE party_id "
        "= :p ORDER BY created_at",
        p=h["party_id"],
    )
    assert [(g["purpose"], g["status"]) for g in got] == [
        ("account", "suppressed"),
        ("legal", "logged"),
    ]
    assert got[0]["status_reason"] == "Opted out of account and service by text"
    # Opting back in is a new row; nothing is deleted.
    post(
        c,
        url + "/preference",
        person=str(h["party_id"]),
        purpose="account",
        channel="sms",
        allowed="yes",
    )
    assert (
        q(world, "SELECT count(*) FROM identity.consent WHERE party_id = :p", p=h["party_id"]) == 2
    )


def test_stop_by_text_blocks_every_text_until_start(world, monkeypatch):
    monkeypatch.setenv("UPP_TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("UPP_PUBLIC_URL", "https://upp.example")
    c = client(world)
    h = household(world)
    hook = TestClient(world["app"], base_url="https://testserver")

    def inbound(body, sid):
        data = {"From": e164(h["mobile"]), "To": "+13135550000", "Body": body, "MessageSid": sid}
        sig = twilio_signature("test-token", "https://upp.example/hooks/twilio/sms", data)
        return hook.post("/hooks/twilio/sms", data=data, headers={"X-Twilio-Signature": sig})

    unsigned = hook.post("/hooks/twilio/sms", data={"From": "+1", "Body": "hi"})
    assert unsigned.status_code == 403
    assert inbound("Is the pool open?", "SM001").status_code == 200
    assert inbound("Is the pool open?", "SM001").status_code == 200  # a retry is one message
    assert inbound("stop", "SM002").status_code == 200
    got = rows(
        world,
        "SELECT body, status, direction FROM comms.message WHERE party_id = :p ORDER BY created_at",
        p=h["party_id"],
    )
    assert [(g["body"], g["status"]) for g in got] == [
        ("Is the pool open?", "received"),
        ("stop", "received"),
    ]
    url = f"/team/residents/{h['agreement_id']}"
    assert "replied STOP" in c.get(url).text
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="sms",
        purpose="legal",
        body="Required notice.",
    )
    assert r.headers["location"].endswith("done=message_suppressed")
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="voice",
        purpose="legal",
        body="Required notice.",
    )
    assert r.headers["location"].endswith("done=message_logged")
    inbound("START", "SM003")
    r = post(
        c,
        url + "/message",
        person=str(h["party_id"]),
        channel="sms",
        purpose="account",
        body="Welcome back.",
    )
    assert r.headers["location"].endswith("done=message_logged")
    assert "Text from" in c.get(url + "/activity?show=communication").text


def test_a_provider_send_and_its_delivery_receipt(world, monkeypatch):
    monkeypatch.setenv("UPP_TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("UPP_PUBLIC_URL", "https://upp.example")
    calls = []

    def fake_post(url, data, headers):
        calls.append((url, data, headers))
        return 201, {}, b'{"sid": "SMfake123", "status": "queued"}'

    world["app"].state.sender = TwilioSendGrid(
        "ACtest", "test-token", "+13135550000", None, None, "https://upp.example", fake_post
    )
    try:
        c = client(world)
        h = household(world)
        url = f"/team/residents/{h['agreement_id']}"
        r = post(
            c,
            url + "/message",
            person=str(h["party_id"]),
            channel="sms",
            purpose="account",
            body="Your package is at the office.",
        )
        assert r.headers["location"].endswith("done=message_sent")
        assert calls[0][0].endswith("/Accounts/ACtest/Messages.json")
        assert b"StatusCallback=https%3A%2F%2Fupp.example%2Fhooks%2Ftwilio%2Fstatus" in calls[0][1]
        data = {"MessageSid": "SMfake123", "MessageStatus": "delivered"}
        sig = twilio_signature("test-token", "https://upp.example/hooks/twilio/status", data)
        TestClient(world["app"], base_url="https://testserver").post(
            "/hooks/twilio/status", data=data, headers={"X-Twilio-Signature": sig}
        )
        assert q(world, "SELECT status FROM comms.message WHERE provider_id = 'SMfake123'") == (
            "delivered"
        )
    finally:
        world["app"].state.sender = None


def test_a_call_is_noted(world):
    c = client(world)
    h = household(world)
    url = f"/team/residents/{h['agreement_id']}"
    r = post(
        c,
        url + "/call",
        person=str(h["party_id"]),
        direction="in",
        notes="Asked about the pool hours.",
    )
    assert r.headers["location"].endswith("done=call_logged")
    assert "Asked about the pool hours." in c.get(url).text


def test_broadcast_reaches_each_household_and_honours_opt_outs(world):
    c = client(world)
    page = c.get("/team/broadcasts?to=all&channel=email&purpose=community").text
    people = int(re.search(r"<b>(\d+)</b> people will get it", page).group(1))
    missing = int(re.search(r"<b>(\d+)</b> with no email address", page).group(1))
    assert people > 0 and missing > 0  # every fifth demo person has no email
    r = c.post(
        "/team/broadcasts",
        data={
            "csrf": csrf(page),
            "to": "all",
            "channel": "email",
            "purpose": "community",
            "subject": "Pool opening",
            "body": "The pool opens Saturday at 10.",
        },
        follow_redirects=False,
    )
    assert "done=broadcast_sent" in r.headers["location"]
    detail = c.get(r.headers["location"]).text
    assert "Pool opening" in detail and "No email address on file" in detail
    bid = r.headers["location"].split("/")[-1].split("?")[0]
    assert (
        q(
            world,
            "SELECT count(*) FROM comms.message WHERE broadcast_id = :b AND status = 'logged'",
            b=bid,
        )
        == people
    )
    assert "Pool opening" in c.get("/team/broadcasts").text
    # An email broadcast needs a subject.
    r = c.post(
        "/team/broadcasts",
        data={
            "csrf": csrf(page),
            "to": "owing",
            "channel": "email",
            "purpose": "community",
            "body": "x",
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("message_subject")


def test_a_resident_opts_out_in_the_portal(world):
    login, home = world["logins"][2]
    me = client(world, login)
    page = me.get("/account").text
    assert "How We Reach You" in page
    r = me.post(
        "/account/reach",
        data={"csrf": csrf(page), "purpose": "community", "channel": "sms", "allowed": "no"},
        follow_redirects=False,
    )
    assert r.headers["location"].split("#")[0].endswith("done=reach_saved")
    assert (
        q(
            world,
            "SELECT granted FROM identity.consent c JOIN identity.user_account u ON "
            "u.party_id = c.party_id WHERE u.login = :l AND c.purpose = 'community'",
            l=login,
        )
        is False
    )
    assert 'aria-pressed="false">Text' in me.get("/account").text


def test_what_was_said_cannot_be_changed(world):
    with world["plain"].connect() as c, pytest.raises(DBAPIError, match="recorded once"):
        c.execute(
            text(
                "UPDATE comms.message SET body = 'edited' WHERE id = (SELECT id "
                "FROM comms.message LIMIT 1)"
            )
        )
    assert Sender().send("sms", "+1", "x").status == "logged"
