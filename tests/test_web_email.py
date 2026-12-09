"""Email (decision 0055): the shared inbox, threads, attachments, notes, filing on the record,
central signatures, opt-outs, and the provider's inbound parse. Synthetic communities only;
nothing leaves the test."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.comms import email as E
from upp.comms.providers import EmailOut, TwilioSendGrid
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_email"
TEAM = "jordan@kingsbrook.example"
KEY = "inbound-test-key"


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


def rows(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).mappings().all()


def one(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def _resident(world, offset=20):
    return rows(
        world,
        "SELECT a.id AS agreement_id, ap.party_id, cp.value AS email FROM agreement.agreement a "
        "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
        "JOIN identity.contact_point cp ON cp.party_id = ap.party_id AND cp.channel = 'email' "
        "WHERE a.status NOT IN ('ended', 'cancelled') AND NOT EXISTS (SELECT 1 FROM "
        "identity.consent k WHERE k.party_id = ap.party_id) ORDER BY a.reference OFFSET :o LIMIT 1",
        o=offset,
    )[0]


def test_signatures_are_central_versioned_and_fill_each_person():
    tmpl = {"body": "{name}\n{title}\n{community}\n{phone} · {email}", "disclaimer": "Private."}
    who = {"name": "Avery Lee", "title": None, "phone": None, "email": "a@x.example"}
    out = E.render(tmpl, who, "Kingsbrook Estates")
    assert out.splitlines() == ["Avery Lee", "Kingsbrook Estates", "", "Private."]


def test_publishing_a_signature_retires_the_last_and_never_edits(world):
    c = client(world)
    page = c.get("/team/signatures").text
    assert "Portfolio Signature" in page and "Community Manager" in page
    assert "(313) 555-0111 · office@kingsbrook.example" in page
    r = c.post(
        "/team/signatures",
        data={
            "csrf": csrf(page),
            "scope": "property",
            "name": "Kingsbrook Signature",
            "body": "{name}, {title}\n{community}\n{phone}",
            "disclaimer": "",
        },
        follow_redirects=False,
    )
    assert "signature_published" in r.headers["location"]
    bad = c.post(
        "/team/signatures",
        data={"csrf": csrf(page), "scope": "property", "name": "X", "body": "{salary}"},
        follow_redirects=False,
    )
    assert "signature_placeholder" in bad.headers["location"]
    page = c.get("/team/signatures").text
    assert "Jordan Reyes, Community Manager" in page
    old = one(world, "SELECT id FROM comms.signature_template WHERE property_id IS NULL")
    with pytest.raises(DBAPIError), world["plain"].begin() as conn:
        conn.execute(
            text("UPDATE comms.signature_template SET body = 'x' WHERE id = :i"), {"i": old}
        )
    c.post(
        "/team/signatures/details",
        data={"csrf": csrf(page), "title": "General Manager", "phone": "(313) 555-0199"},
    )
    assert "Jordan Reyes, General Manager" in c.get("/team/signatures").text


def test_a_new_email_is_threaded_filed_signed_and_keeps_its_files(world):
    h = _resident(world)
    c = client(world)
    page = c.get("/team/inbox/new", params={"to": h["email"]}).text
    assert f"resident:{h['party_id']}:{h['agreement_id']}" in page
    r = c.post(
        "/team/inbox/send",
        data={
            "csrf": csrf(page),
            "to": "",
            "cc": "",
            "who": f"resident:{h['party_id']}:{h['agreement_id']}",
            "purpose": "account",
            "subject": "Your new gate code",
            "body": "The new gate code is on your portal.",
        },
        files=[("files", ("welcome.pdf", b"%PDF-1.4 test", "application/pdf"))],
        follow_redirects=False,
    )
    assert "email_logged" in r.headers["location"]
    tid = r.headers["location"].split("/")[3].split("?")[0]
    (t,) = rows(world, "SELECT * FROM comms.email_thread WHERE id = :t", t=tid)
    assert (t.record_kind, str(t.agreement_id), t.status) == (
        "resident",
        str(h["agreement_id"]),
        "waiting",
    )
    (m,) = rows(
        world,
        "SELECT m.body, m.status, m.to_value, e.header_id, e.signature_id, e.to_addresses FROM "
        "comms.email e JOIN comms.message m ON m.id = e.message_id WHERE e.thread_id = :t",
        t=tid,
    )
    assert m.status == "logged" and m.to_value == h["email"].lower()
    assert "Jordan Reyes" in m.body and "\n-- \n" in m.body and m.signature_id is not None
    assert m.header_id.endswith("@kingsbrook.example>")
    page = c.get(f"/team/inbox/{tid}").text
    assert "welcome.pdf" in page and "Your new gate code" in page
    fid = one(world, "SELECT id FROM comms.email_attachment WHERE filename = 'welcome.pdf'")
    f = c.get(f"/team/inbox/files/{fid}")
    assert f.content == b"%PDF-1.4 test" and "attachment" in f.headers["content-disposition"]
    assert f.headers["content-type"] == "application/octet-stream"
    household = c.get(f"/team/residents/{h['agreement_id']}").text
    assert f"/team/inbox/{tid}" in household


def test_an_opt_out_suppresses_but_a_required_notice_goes(world):
    h = _resident(world, 21)
    with world["plain"].begin() as conn:
        conn.execute(
            text(
                "INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence) "
                "VALUES (:p, 'account', 'email', false, 'test')"
            ),
            {"p": h["party_id"]},
        )
    c = client(world)
    page = c.get("/team/inbox/new").text
    who = f"resident:{h['party_id']}:{h['agreement_id']}"
    for purpose, expected in (("account", "email_suppressed"), ("legal", "email_logged")):
        r = c.post(
            "/team/inbox/send",
            data={
                "csrf": csrf(page),
                "who": who,
                "purpose": purpose,
                "subject": "Notice",
                "body": "Body",
            },  # fmt: skip
            follow_redirects=False,
        )
        assert expected in r.headers["location"]


def test_household_email_goes_through_the_client(world):
    h = _resident(world, 22)
    c = client(world)
    page = c.get(f"/team/residents/{h['agreement_id']}").text
    c.post(
        f"/team/residents/{h['agreement_id']}/message",
        data={
            "csrf": csrf(page),
            "person": str(h["party_id"]),
            "channel": "email",
            "purpose": "account",
            "subject": "Pool hours",
            "body": "The pool opens at 9 tomorrow.",
        },
    )
    n = one(
        world,
        "SELECT count(*) FROM comms.email_thread WHERE agreement_id = :a AND subject = "
        "'Pool hours'",
        a=h["agreement_id"],
    )
    assert n == 1


def _inbound(c, **fields):
    return c.post(f"/hooks/sendgrid/inbound/{KEY}", data=fields)


def test_replies_thread_back_and_strangers_are_filed_as_prospects(world, monkeypatch):
    monkeypatch.setenv("UPP_SENDGRID_INBOUND_KEY", KEY)
    hook = TestClient(world["app"], base_url="https://testserver")
    assert hook.post("/hooks/sendgrid/inbound/wrong", data={}).status_code == 403
    tid = one(world, "SELECT id FROM comms.email_thread WHERE subject = 'Your new gate code'")
    header = one(
        world,
        "SELECT header_id FROM comms.email WHERE thread_id = :t AND header_id IS NOT NULL",
        t=tid,
    )
    r = hook.post(
        f"/hooks/sendgrid/inbound/{KEY}",
        data={
            "from": "Resident <someone@resident.example>",
            "to": "office@kingsbrook.example",
            "subject": "Re: Your new gate code",
            "text": "Thank you, it works.",
            "headers": f"Message-ID: <r1@resident.example>\nIn-Reply-To: {header}\n",
        },
        files=[("attachment1", ("gate.jpg", b"\xff\xd8\xff", "image/jpeg"))],
    )
    assert r.status_code == 200
    (t,) = rows(world, "SELECT status, (SELECT count(*) FROM comms.email e WHERE e.thread_id = "
                "t.id) AS n FROM comms.email_thread t WHERE t.id = :t", t=tid)  # fmt: skip
    assert (t.status, t.n) == ("open", 2)
    assert one(world, "SELECT count(*) FROM comms.email_attachment WHERE filename = 'gate.jpg'")
    # The same delivery again is the same email.
    hook.post(
        f"/hooks/sendgrid/inbound/{KEY}",
        data={
            "from": "someone@resident.example",
            "to": "office@kingsbrook.example",
            "subject": "Re: Your new gate code",
            "text": "Thank you, it works.",
            "headers": f"Message-ID: <r1@resident.example>\nIn-Reply-To: {header}\n",
        },
    )
    assert one(world, "SELECT count(*) FROM comms.email WHERE thread_id = :t", t=tid) == 2
    # Not one of our mailboxes: dropped.
    hook.post(
        f"/hooks/sendgrid/inbound/{KEY}",
        data={
            "from": "a@b.example",
            "to": "nobody@elsewhere.example",
            "subject": "x",
            "text": "y",
            "headers": "",
        },  # fmt: skip
    )
    assert one(world, "SELECT count(*) FROM comms.email WHERE from_address = 'a@b.example'") == 0

    c = client(world)
    stranger = one(world, "SELECT id FROM comms.email_thread WHERE subject = 'Homes for sale?'")
    page = c.get(f"/team/inbox/{stranger}").text
    assert "File This Conversation" in page and "formatting is not displayed" in page
    c.post(
        f"/team/inbox/{stranger}/file",
        data={"csrf": csrf(page), "who": "new", "given": "Jamie", "family": "Okafor"},
    )
    (f,) = rows(
        world,
        "SELECT t.record_kind, (SELECT value FROM identity.contact_point cp WHERE cp.party_id "
        "= t.party_id AND cp.channel = 'email') AS email FROM comms.email_thread t WHERE "
        "t.id = :t",
        t=stranger,
    )
    assert (f.record_kind, f.email) == ("prospect", "jamie.okafor@mail.example")


def test_notes_status_and_assignment(world):
    c = client(world)
    tid = one(world, "SELECT id FROM comms.email_thread WHERE subject = 'Your new gate code'")
    page = c.get(f"/team/inbox/{tid}").text
    c.post(f"/team/inbox/{tid}/note", data={"csrf": csrf(page), "body": "Code changes monthly."})
    jordan = one(
        world,
        "SELECT party_id FROM identity.user_account WHERE lower(login) = :l",
        l=TEAM,
    )
    c.post(
        f"/team/inbox/{tid}/status",
        data={"csrf": csrf(page), "status": "closed", "assignee": str(jordan)},
    )
    page = c.get(f"/team/inbox/{tid}").text
    assert "Code changes monthly." in page and "Internal Note" in page
    assert "Assigned to Jordan Reyes" in page
    log = c.get("/team/inbox", params={"folder": "closed"}).text
    assert f"/team/inbox/{tid}" in log
    assert "Fence panel down" in c.get("/team/inbox", params={"folder": "all"}).text
    found = c.get("/team/inbox", params={"folder": "all", "q": "fence"}).text
    assert "Fence panel down" in found and "Your new gate code" not in found


def test_threads_and_messages_are_never_rewritten(world):
    tid = one(world, "SELECT thread_id FROM comms.email_note LIMIT 1")
    for sql in (
        "UPDATE comms.email_thread SET subject = 'x' WHERE id = :t",
        "DELETE FROM comms.email_thread WHERE id = :t",
        "UPDATE comms.email SET from_address = 'x' WHERE thread_id = :t",
        "UPDATE comms.email_note SET body = 'x' WHERE thread_id = :t",
    ):
        with pytest.raises(DBAPIError), world["plain"].begin() as conn:
            conn.execute(text(sql), {"t": tid})


def test_sendgrid_carries_reply_headers_copies_and_files():
    sent = {}

    def post(url, data, headers):
        sent["url"], sent["payload"] = url, json.loads(data)
        return 202, {"X-Message-Id": "sg-1"}, b""

    t = TwilioSendGrid(None, None, None, "SG.key", "x@y.example", None, post=post)
    out = t.send_email(
        EmailOut(
            from_address="office@kingsbrook.example",
            from_name="Jordan Reyes · Kingsbrook Estates",
            to=("a@b.example",),
            cc=("c@d.example",),
            subject="Re: Gate",
            text="Hello",
            header_id="<m2@kingsbrook.example>",
            in_reply_to="<m1@kingsbrook.example>",
            references=("<m1@kingsbrook.example>",),
            attachments=(("a.txt", "text/plain", b"hi"),),
        )
    )
    assert (out.status, out.provider_id) == ("sent", "sg-1")
    p = sent["payload"]
    assert p["personalizations"][0]["cc"] == [{"email": "c@d.example"}]
    assert p["reply_to"] == {"email": "office@kingsbrook.example"}
    assert p["headers"]["In-Reply-To"] == "<m1@kingsbrook.example>"
    assert p["attachments"][0] == {
        "content": "aGk=",
        "filename": "a.txt",
        "type": "text/plain",
        "disposition": "attachment",
    }


def test_fair_housing_holds_wording_on_new_emails_and_replies(world):
    c = client(world)
    page = c.get("/team/inbox/new").text
    before = one(world, "SELECT count(*) FROM fairhousing.wording_check WHERE outcome = 'held'")
    r = c.post(
        "/team/inbox/send",
        data={
            "csrf": csrf(page),
            "to": "someone@mail.example",
            "who": "none",
            "purpose": "account",
            "subject": "Homes available",
            "body": "A quiet home, no children please.",
        },
        follow_redirects=False,
    )
    assert "email_fair_housing" in r.headers["location"]
    tid = one(world, "SELECT id FROM comms.email_thread WHERE subject = 'Homes for sale?'")
    page = c.get(f"/team/inbox/{tid}").text
    r = c.post(
        f"/team/inbox/{tid}/reply",
        data={"csrf": csrf(page), "to": "jamie.okafor@mail.example", "body": "No kids."},
        follow_redirects=False,
    )
    assert "email_fair_housing" in r.headers["location"]
    after = one(world, "SELECT count(*) FROM fairhousing.wording_check WHERE outcome = 'held'")
    assert after == before + 2
    assert not one(world, "SELECT count(*) FROM comms.message WHERE body LIKE '%no children%'")
