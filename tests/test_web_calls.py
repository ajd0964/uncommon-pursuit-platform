"""Calls (decision 0052): every call recorded and transcribed, on the record of the resident,
vendor or prospect; the same notice on every call; the provider's voice webhooks. Synthetic
communities only; nothing rings and no audio leaves the test."""

from __future__ import annotations

import io
import math
import re
import struct
import wave

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.comms.calls import withhold
from upp.comms.providers import Sender, TwilioSendGrid, twilio_signature
from upp.ledger import ledger_engine
from upp.service import voice
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_calls"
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
    app.state.sender = None
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def rows(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).mappings().all()


def one(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def _wav(seconds=1.0) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(800 * math.sin(n / 9))) for n in range(int(8000 * seconds))
            )
        )
    return buf.getvalue()


class _Ear:
    name = "test-ear"

    def transcribe(self, content, media_type):
        return voice.Heard(
            "Calling about the gate code. My card is 4111 1111 1111 1111, thank you.", "en"
        )


def _household(world):
    return rows(
        world,
        "SELECT a.id AS agreement_id, ap.party_id, cp.value AS phone FROM agreement.agreement a "
        "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
        "JOIN identity.contact_point cp ON cp.party_id = ap.party_id AND cp.channel = 'voice' "
        "WHERE a.status = 'active' AND NOT EXISTS (SELECT 1 FROM comms.message m "
        "WHERE m.party_id = ap.party_id AND m.channel = 'voice') ORDER BY a.reference DESC LIMIT 1",
    )[0]


def test_the_consent_library_and_the_notice(world):
    rules = {
        r.jurisdiction: r
        for r in rows(
            world,
            "SELECT jurisdiction, value, confidence, counsel_review, source_url FROM "
            "governance.jurisdiction_rule WHERE topic = 'call.recording_consent'",
        )
    }
    assert rules["US"].value == {"all_party": False}
    assert rules["US-CA"].value == {"all_party": True} and rules["US-MI"].value["all_party"]
    assert all(r.confidence == "inferred" and r.counsel_review == "pending" for r in rules.values())
    assert one(world, "SELECT comms.all_party('US-TX')") is False  # federal floor
    notice = one(world, "SELECT comms.recording_notice(:p)", p=world["property"])
    assert "recorded and transcribed" in notice and "Kingsbrook" in notice


def test_every_call_button_places_a_recorded_call_on_the_record(world):
    h = _household(world)
    c = client(world)
    household = c.get(f"/team/residents/{h['agreement_id']}").text
    assert "/team/calls/dial?to=" in household and "Place a recorded call" in household
    page = c.get("/team/calls/dial", params={"to": h["phone"]}).text
    assert str(h["party_id"]) in page and "What They Hear First" in page
    r = c.post(
        "/team/calls/place",
        data={
            "csrf": csrf(page),
            "who": f"{h['party_id']}:{h['agreement_id']}",
            "bridge_to": "(313) 555-0111",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "call_simulated" in r.headers["location"]
    call_id = r.headers["location"].split("/")[3].split("?")[0]
    (row,) = rows(
        world,
        "SELECT m.status, m.agreement_id, m.direction, c.jurisdiction, c.all_party, c.notice, "
        "c.bridge_to FROM comms.message m JOIN comms.call c ON c.message_id = m.id "
        "WHERE m.id = :m",
        m=call_id,
    )
    assert row.status == "logged" and row.direction == "out"
    assert str(row.agreement_id) == str(h["agreement_id"])
    assert (row.jurisdiction, row.all_party, row.bridge_to) == ("US-MI", True, "+13135550111")
    assert "recorded and transcribed" in row.notice
    detail = c.get(f"/team/calls/{call_id}").text
    assert "Simulated call" in detail and "Add a recording" in detail
    assert "every party must consent" in detail
    assert f"/team/calls/{call_id}" in c.get(f"/team/residents/{h['agreement_id']}").text


def test_a_recording_is_transcribed_with_card_numbers_withheld_and_corrections_kept(world):
    c = client(world)
    call_id = rows(
        world,
        "SELECT m.id FROM comms.message m JOIN comms.call c ON c.message_id = m.id WHERE "
        "m.status = 'logged' AND NOT EXISTS (SELECT 1 FROM comms.call_recording r WHERE "
        "r.message_id = m.id) LIMIT 1",
    )[0].id
    page = c.get(f"/team/calls/{call_id}").text
    voice.use_engine(_Ear())
    try:
        r = c.post(
            f"/team/calls/{call_id}/recording",
            data={"csrf": csrf(page)},
            files={"recording": ("call.wav", _wav(), "audio/x-wav")},
            follow_redirects=False,
        )
    finally:
        voice.use_engine(None)
    assert "recording_saved" in r.headers["location"]
    page = c.get(f"/team/calls/{call_id}").text
    assert "gate code" in page and "[card number withheld]" in page and "4111" not in page
    assert "Transcribed by test-ear" in page
    (rec,) = rows(world, "SELECT id FROM comms.call_recording WHERE message_id = :m", m=call_id)
    assert c.get(f"/team/calls/{call_id}/audio/{rec.id}").content[:4] == b"RIFF"
    c.post(
        f"/team/calls/{call_id}/transcript",
        data={"csrf": csrf(page), "words": "Calling about the gate code for the pool."},
    )
    page = c.get(f"/team/calls/{call_id}").text
    assert "gate code for the pool" in page and "Typed by Jordan" in page
    assert "Earlier Transcripts" in page
    n = one(world, "SELECT count(*) FROM comms.call_transcript WHERE recording_id = :r", r=rec.id)
    assert n == 2


def test_recordings_and_their_words_are_never_changed(world):
    rid = one(world, "SELECT id FROM comms.call_recording LIMIT 1")
    for sql in (
        "UPDATE comms.call_recording SET seconds = 1 WHERE id = :r",
        "DELETE FROM comms.call_recording WHERE id = :r",
        "UPDATE comms.call_transcript SET words = 'x' WHERE recording_id = :r",
        "UPDATE comms.call SET notice = 'x' WHERE message_id = (SELECT message_id FROM "
        "comms.call_recording WHERE id = :r)",
    ):
        with pytest.raises(DBAPIError), world["plain"].begin() as conn:
            conn.execute(text(sql), {"r": rid})
    sms = one(world, "SELECT id FROM comms.message WHERE channel = 'sms' LIMIT 1")
    if sms is not None:
        with pytest.raises(DBAPIError), world["plain"].begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO comms.call_recording (message_id, media_type, content, source) "
                    "VALUES (:m, 'audio/wav', '\\x00', 'upload')"
                ),
                {"m": sms},
            )


def test_a_caller_may_ask_us_to_stop_recording(world):
    c = client(world)
    call_id = rows(
        world,
        "SELECT m.id FROM comms.call c JOIN comms.message m ON m.id = c.message_id WHERE "
        "NOT EXISTS (SELECT 1 FROM comms.call_stop s WHERE s.message_id = m.id) LIMIT 1",
    )[0].id
    page = c.get(f"/team/calls/{call_id}").text
    assert "Stop Recording" in page
    c.post(f"/team/calls/{call_id}/stop", data={"csrf": csrf(page), "why": ""})
    (s,) = rows(world, "SELECT why, stopped_by FROM comms.call_stop WHERE message_id = :m",
                m=call_id)  # fmt: skip
    assert "not be recorded" in s.why and s.stopped_by.startswith("Jordan")
    assert "Stopped" in c.get(f"/team/calls/{call_id}").text


def test_an_unknown_caller_hears_the_notice_and_is_filed_as_a_prospect(world, monkeypatch):
    monkeypatch.setenv("UPP_TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("UPP_PUBLIC_URL", "https://upp.example")
    hook = TestClient(world["app"], base_url="https://testserver")
    data = {"From": "+13125559876", "To": "+13135550100", "CallSid": "CA-test-unknown"}
    sig = twilio_signature("test-token", "https://upp.example/hooks/twilio/voice", data)
    assert hook.post("/hooks/twilio/voice", data=data).status_code == 403
    twiml = hook.post("/hooks/twilio/voice", data=data, headers={"X-Twilio-Signature": sig}).text
    assert "recorded and transcribed" in twiml and 'record="record-from-answer-dual"' in twiml
    assert "+13135550111" in twiml  # the office line rings
    assert twiml.index("<Say>") < twiml.index("<Dial")  # the notice comes before anyone speaks
    again = hook.post("/hooks/twilio/voice", data=data, headers={"X-Twilio-Signature": sig})
    assert again.status_code == 200
    n = one(world, "SELECT count(*) FROM comms.message WHERE provider_id = 'CA-test-unknown'")
    assert n == 1  # a retried webhook is the same call
    call_id = one(world, "SELECT id FROM comms.message WHERE provider_id = 'CA-test-unknown'")

    # Not one of our numbers.
    other = {"From": "+13125559876", "To": "+12125550000", "CallSid": "CA-test-other"}
    sig2 = twilio_signature("test-token", "https://upp.example/hooks/twilio/voice", other)
    resp = hook.post("/hooks/twilio/voice", data=other, headers={"X-Twilio-Signature": sig2})
    assert "not in service" in resp.text

    # The recording arrives, is fetched from the provider and transcribed.
    class Fetch(Sender):
        def fetch_recording(self, url):
            assert url == "https://api.twilio.com/rec/RE1"
            return _wav()

    world["app"].state.sender = Fetch()
    voice.use_engine(_Ear())
    try:
        rec = {
            "CallSid": "CA-test-unknown",
            "RecordingSid": "RE-test-1",
            "RecordingUrl": "https://api.twilio.com/rec/RE1",
            "RecordingDuration": "47",
            "RecordingStatus": "completed",
        }
        sig3 = twilio_signature("test-token", "https://upp.example/hooks/twilio/recording", rec)
        ok = hook.post("/hooks/twilio/recording", data=rec, headers={"X-Twilio-Signature": sig3})
        assert ok.status_code == 200
    finally:
        voice.use_engine(None)
        world["app"].state.sender = None
    (r,) = rows(
        world,
        "SELECT r.seconds, r.source, t.words, t.kind FROM comms.call_recording r JOIN "
        "comms.call_transcript t ON t.recording_id = r.id WHERE r.provider_id = 'RE-test-1'",
    )
    assert (float(r.seconds), r.source, r.kind) == (47.0, "provider", "machine")
    assert "[card number withheld]" in r.words

    c = client(world)
    log = c.get("/team/calls", params={"show": "unfiled"}).text
    assert f"/team/calls/{call_id}" in log and "Not filed" in log
    page = c.get(f"/team/calls/{call_id}").text
    assert "File This Call" in page
    c.post(
        f"/team/calls/{call_id}/file",
        data={"csrf": csrf(page), "who": "new", "given": "Dana", "family": "Okafor"},
    )
    (f,) = rows(
        world,
        "SELECT f.record_kind, p.given_name, EXISTS (SELECT 1 FROM identity.party_role pr WHERE "
        "pr.party_id = p.id AND pr.role = 'prospect') AS prospect, (SELECT value FROM "
        "identity.contact_point cp WHERE cp.party_id = p.id) AS phone FROM comms.call_filing f "
        "JOIN identity.party p ON p.id = f.party_id WHERE f.message_id = :m",
        m=call_id,
    )
    assert (f.record_kind, f.given_name, f.prospect, f.phone) == (
        "prospect",
        "Dana",
        True,
        "+13125559876",
    )
    assert "Dana Okafor" in c.get("/team/calls", params={"show": "prospect"}).text


def test_the_provider_rings_the_team_member_then_plays_the_notice_and_records(world):
    sent = {}

    def post(url, data, headers):
        sent["url"], sent["data"] = url, data.decode()
        return 201, {}, b'{"sid": "CA-out-1"}'

    t = TwilioSendGrid("AC1", "tok", "+13135550100", None, None, "https://upp.example", post=post)
    out = t.place_call("(313) 555-0142", "+13135550111", "abc")
    assert (out.status, out.provider_id) == ("sent", "CA-out-1")
    from urllib.parse import parse_qs

    fields = parse_qs(sent["data"])
    assert fields["To"] == ["+13135550111"] and sent["url"].endswith("/Calls.json")
    twiml = fields["Twiml"][0]
    assert 'record="record-from-answer-dual"' in twiml
    assert "https://upp.example/hooks/twilio/notice?p=abc" in twiml and "+13135550142" in twiml
    assert Sender().place_call("1", "2", "x").status == "logged"
    assert t.fetch_recording("https://evil.example/rec") is None  # only Twilio's own host


def test_vendor_calls_are_on_the_vendor_and_buttons_route_through_the_platform(world):
    c = client(world)
    vid = one(
        world,
        "SELECT v.id FROM service.vendor v WHERE EXISTS (SELECT 1 FROM comms.message m "
        "WHERE m.party_id = v.party_id AND m.channel = 'voice')",
    )
    page = c.get(f"/team/vendors/{vid}").text
    assert "Place A Recorded Call" in page and "curb valve" in page
    assert 'href="tel:' not in page
    log = c.get("/team/calls").text
    assert "Call Log" in log and "Vendor" in log and "Resident" in log
    assert "card details" not in log  # the stop reason lives on the call, not the log
    found = c.get("/team/calls", params={"q": "curb valve"}).text
    assert "curb valve" in found


def test_withhold_keeps_phone_and_site_numbers():
    words = withhold("Card 4111-1111-1111-1111, SSN 123 45 6789, site 042, call 313 555 0101.")
    assert "[card number withheld]" in words and "[number withheld]" in words
    assert "site 042" in words and "313 555 0101" in words


def test_an_accommodation_asked_on_a_call_is_written_down_from_the_call(world):
    c = client(world)
    call = one(
        world, "SELECT id FROM comms.call_log WHERE agreement_id IS NOT NULL ORDER BY created_at"
    )
    agreement = one(world, "SELECT agreement_id FROM comms.call_log WHERE id = :i", i=call)
    page = c.get(f"/team/calls/{call}").text
    link = re.search(r'href="(/team/fair-housing/requests/new\?[^"]+)"', page).group(1)
    form = c.get(link.replace("&amp;", "&")).text
    assert f'value="{agreement}" selected' in form
    assert 'value="phone" selected' in form
    r = c.post(
        "/team/fair-housing/requests/new",
        data={
            "csrf": csrf(form),
            "household": str(agreement),
            "kind": "accommodation",
            "channel": "phone",
            "asked": "Could the office call instead of sending letters? My eyesight is poor.",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert (
        one(
            world,
            "SELECT channel FROM fairhousing.request WHERE agreement_id = :a AND asked LIKE "
            "'%eyesight%'",
            a=agreement,
        )
        == "phone"
    )
