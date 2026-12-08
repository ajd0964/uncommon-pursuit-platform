"""Polls (decision 0045): a draft of one question, sent once to a group as a broadcast with
each person's own link, answered by link, portal or a text reply of one number, with live
results; the team polled in the console; never a follow-up and never in the survey scores.
Synthetic community only."""

from __future__ import annotations

import re
from datetime import date, timedelta
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.comms.providers import Sender, e164, twilio_signature
from upp.ledger import ledger_engine
from upp.survey import poll as pl
from upp.survey import service as sv
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_polls"
TEAM = "jordan@kingsbrook.example"
_numbers = count(7100)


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
        "logins": result["logins"],
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def rows(world, sql, **p):
    with world["plain"].connect() as c:
        return [dict(r) for r in c.execute(text(sql), p).mappings()]


def one(world, sql, **p):
    with world["plain"].connect() as c:
        return c.execute(text(sql), p).scalar()


def _poll(
    world,
    question,
    *,
    ask="choice",
    choices=("A", "B", "C"),
    key="all",
    channel="sms",
    days=5,
    show=True,
    kind="resident",
) -> tuple[str, pl.Sent]:
    with Session(world["plain"]) as s:
        pid = pl.save_draft(
            s.connection(),
            world["prop"],
            question=question,
            ask=ask,
            choices=list(choices) if ask == "choice" else None,
            audience_kind=kind,
        )
        sent = pl.send_poll(
            s,
            Sender(),
            poll_id=pid,
            property_id=world["prop"],
            community="Kingsbrook Estates",
            audience_key=key,
            channel=channel,
            closes_on=date.today() + timedelta(days=days),
            show_results=show,
            today=date.today(),
            base_url="https://testserver",
        )
        s.commit()
        return pid, sent


def test_demo_polls_and_the_polls_screen(world):
    c = client(world)
    page = c.get("/team/polls").text
    assert '<h1 class="serif">Polls</h1>' in page
    assert "Which Saturday suits you best for the summer cookout?" in page
    assert "Should the pool stay open until 10 PM on summer weekends?" in page
    assert "Closed" in page and "Draft" in page and "New Poll" in page
    # The team's own poll waits for Jordan, on the screen and on Today.
    assert "Asked of You" in page and "monthly team lunch" in page
    assert "A poll for the team" in c.get("/team").text
    assert 'href="/team/polls"' in c.get("/team/surveys").text  # the rail


def test_draft_edit_send_and_results(world):
    c = client(world)
    page = c.get("/team/polls").text
    bad = c.post(
        "/team/polls/new",
        data={"csrf": csrf(page), "question": "Pick one", "ask": "choice", "choices": "Only"},
    )
    assert bad.status_code == 422 and "two to eight choices" in bad.text
    r = c.post(
        "/team/polls/new",
        data={
            "csrf": csrf(page),
            "question": "Which evening suits the town hall?",
            "ask": "choice",
            "choices": "Monday\nTuesday\n\nTuesday\nWednesday",
            "for": "resident",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    url = r.headers["location"]
    page = c.get(url).text
    assert "Send It" in page and "The Text They Receive" in page
    assert "Reply 1 for Monday, 2 for Tuesday, 3 for Wednesday" in page  # duplicates dropped
    r = c.post(
        url + "/save",
        data={
            "csrf": csrf(page),
            "question": "Which evening suits the town hall meeting?",
            "ask": "confirm",
            "choices": "",
            "for": "resident",
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=poll_saved")
    page = c.get(url).text
    assert "Which evening suits the town hall meeting?" in page
    late = (date.today() + timedelta(days=pl.LONGEST_OPEN_DAYS + 1)).isoformat()
    r = c.post(
        url + "/send",
        data={
            "csrf": csrf(page),
            "to": "all",
            "channel": "email",
            "closes_on": late,
            "show_results": "yes",
        },
    )
    assert r.status_code == 422 and "closing date" in r.text
    r = c.post(
        url + "/send",
        data={
            "csrf": csrf(page),
            "to": "owing",
            "channel": "email",
            "closes_on": (date.today() + timedelta(days=3)).isoformat(),
            "show_results": "yes",
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=poll_sent")
    pid = url.rsplit("/", 1)[1]
    p = rows(world, "SELECT * FROM survey.survey WHERE id = :s", s=pid)[0]
    assert p["status"] == "live" and p["audience_label"] == "Households with an open balance"
    assert p["broadcast_id"] is not None
    b = rows(world, "SELECT * FROM comms.broadcast WHERE id = :b", b=p["broadcast_id"])[0]
    assert b["purpose"] == "survey" and b["channel"] == "email"
    asked = one(world, "SELECT count(*) FROM survey.invitation WHERE survey_id = :s", s=pid)
    owing = one(
        world,
        "SELECT count(DISTINCT ap.party_id) FROM agreement.agreement_party ap "
        "WHERE ap.role = 'lessee' AND ap.agreement_id IN (SELECT agreement_id FROM "
        "ledger.journal_line WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL "
        "GROUP BY agreement_id HAVING sum(signed_amount) > 0)",
    )
    assert 0 < asked <= owing
    # Every email that went carries the person's own link; anyone else waits in the portal.
    msgs = rows(
        world, "SELECT body FROM comms.message WHERE broadcast_id = :b", b=p["broadcast_id"]
    )
    assert msgs and all("https://testserver/s/" in m["body"] for m in msgs)
    portal = one(
        world,
        "SELECT count(*) FROM survey.invitation WHERE survey_id = :s AND delivery = 'portal'",
        s=pid,
    )
    assert portal + len(msgs) == asked
    page = c.get(url).text
    assert "Results" in page and "Close Now" in page and 'http-equiv="refresh"' in page
    # A sent poll's question never changes.
    r = c.post(
        url + "/save",
        data={"csrf": csrf(page), "question": "Changed?", "ask": "confirm", "for": "resident"},
    )
    assert r.status_code == 422 and "never changes" in r.text
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(
            text("UPDATE survey.survey SET closes_on = closes_on + 30 WHERE id = :s"), {"s": pid}
        )


def test_link_answer_counts_and_shows_results_and_opens_no_follow_up(world):
    pid, sent = _poll(
        world,
        "Which colour for the new mailboxes?",
        choices=("Black", "Bronze", "White"),
        channel="email",
    )
    tokens = list(sent.tokens.values())
    assert len(tokens) == sent.asked >= 6
    hook = TestClient(world["app"], base_url="https://testserver")
    page = hook.get(f"/s/{tokens[0]}").text
    assert "Poll" in page and "Which colour for the new mailboxes?" in page
    qid = re.search(r'name="q_([0-9a-f-]+)"', page).group(1)
    for n, token in enumerate(tokens[:6]):
        r = hook.post(
            f"/s/{token}",
            data={f"q_{qid}": ["Black", "Bronze", "Bronze"][n % 3]},
            follow_redirects=False,
        )
        assert r.status_code == 303
    done = hook.get(f"/s/{tokens[0]}?done=thanks").text
    assert "Your answer is counted." in done and "Results So Far" in done
    assert "67%" in done and "33%" in done and "6 answers so far" in done
    bad = hook.post(f"/s/{tokens[7]}", data={f"q_{qid}": "Purple"})
    assert bad.status_code == 422
    assert (
        one(
            world,
            "SELECT count(*) FROM survey.follow_up f JOIN survey.response r "
            "ON r.id = f.response_id WHERE r.survey_id = :s",
            s=pid,
        )
        == 0
    )
    # The poll stays out of the survey scores and the survey list.
    with Session(world["plain"]) as s:
        assert all(r["survey_kind"] != "poll" for r in sv.responses(s, [world["prop"]], limit=200))
        assert all(x["kind"] != "poll" for x in sv.surveys(s.connection(), world["prop"]))
    c = client(world)
    page = c.get(f"/team/polls/{pid}").text
    assert "Bronze" in page and "4 · 67%" in page


def test_results_hidden_when_the_team_says_so_and_under_five(world):
    pid, sent = _poll(world, "Hidden results?", ask="confirm", channel="email", show=False)
    hook = TestClient(world["app"], base_url="https://testserver")
    token = next(iter(sent.tokens.values()))
    qid = re.search(r'name="q_([0-9a-f-]+)"', hook.get(f"/s/{token}").text).group(1)
    hook.post(f"/s/{token}", data={f"q_{qid}": "yes"})
    assert "Results So Far" not in hook.get(f"/s/{token}?done=thanks").text
    pid, sent = _poll(world, "Few answers?", ask="confirm", channel="email")
    token = next(iter(sent.tokens.values()))
    qid = re.search(r'name="q_([0-9a-f-]+)"', hook.get(f"/s/{token}").text).group(1)
    hook.post(f"/s/{token}", data={f"q_{qid}": "no"})
    assert "Results So Far" not in hook.get(f"/s/{token}?done=thanks").text  # one answer


def test_answer_by_text_reply(world, monkeypatch):
    monkeypatch.setenv("UPP_TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("UPP_PUBLIC_URL", "https://upp.example")
    h = rows(
        world,
        "SELECT a.id AS agreement_id, ap.party_id FROM agreement.agreement a "
        "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
        "WHERE a.status NOT IN ('ended', 'cancelled') AND NOT EXISTS (SELECT 1 FROM "
        "identity.consent k WHERE k.party_id = ap.party_id) "
        "AND EXISTS (SELECT 1 FROM agreement.agreement_space x WHERE x.agreement_id = a.id) "
        "ORDER BY a.id DESC LIMIT 1",
    )[0]
    mobile = f"(313) 555-{next(_numbers)}"
    with world["plain"].begin() as conn:
        for ch in ("sms", "voice"):
            conn.execute(
                text(
                    "INSERT INTO identity.contact_point (party_id, channel, value) "
                    "VALUES (:p, CAST(:c AS identity.channel), :v)"
                ),
                {"p": h["party_id"], "c": ch, "v": mobile},
            )
    pid, sent = _poll(
        world, "Best time for bulk trash pickup?", choices=("Morning", "Afternoon"), channel="sms"
    )
    inv = rows(
        world,
        "SELECT * FROM survey.invitation WHERE survey_id = :s AND party_id = :p",
        s=pid,
        p=h["party_id"],
    )[0]
    assert inv["channel"] == "sms"
    body = one(world, "SELECT body FROM comms.message WHERE id = :m", m=inv["message_id"])
    assert "Reply 1 for Morning, 2 for Afternoon" in body and "Reply STOP" in body
    hook = TestClient(world["app"], base_url="https://testserver")

    def inbound(text_, sid):
        data = {"From": e164(mobile), "To": "+13135550000", "Body": text_, "MessageSid": sid}
        sig = twilio_signature("test-token", "https://upp.example/hooks/twilio/sms", data)
        return hook.post("/hooks/twilio/sms", data=data, headers={"X-Twilio-Signature": sig})

    out = inbound("9", "SMPOLL1")  # not a choice: kept as an ordinary message
    assert out.text == "<Response/>"
    out = inbound(" 2 ", "SMPOLL2")
    assert "Afternoon, is counted" in out.text
    got = rows(
        world,
        "SELECT r.via, a.choice FROM survey.response r JOIN survey.answer a "
        "ON a.response_id = r.id WHERE r.invitation_id = :i",
        i=inv["id"],
    )
    assert got == [{"via": "text", "choice": "Afternoon"}]
    # A second number never changes the answer; it goes to any older poll still open.
    inbound("1", "SMPOLL3")
    assert (
        one(world, "SELECT count(*) FROM survey.response WHERE invitation_id = :i", i=inv["id"])
        == 1
    )
    c = client(world)
    timeline = c.get(f"/team/residents/{h['agreement_id']}/activity?show=survey").text
    assert "Poll answered" in timeline and "by text reply" in timeline


def test_portal_answer_and_close(world):
    login, h = world["logins"][3]
    pid, sent = _poll(world, "Should we add a second dog station?", ask="confirm", channel="portal")
    assert sent.portal_only == sent.asked
    r = client(world, login)
    home = r.get("/").text
    assert "One question, a poll" in home and "Should we add a second dog station?" in home
    inv = one(
        world,
        "SELECT id FROM survey.invitation WHERE survey_id = :s AND party_id = :p",
        s=pid,
        p=h.party_id,
    )
    page = r.get(f"/surveys/{inv}").text
    qid = re.search(r'name="q_([0-9a-f-]+)"', page).group(1)
    r.post(f"/surveys/{inv}", data={"csrf": csrf(page), f"q_{qid}": "yes"})
    assert "Your answer is counted." in r.get(f"/surveys/{inv}").text
    # The team closes it; no one else can answer.
    c = client(world)
    page = c.get(f"/team/polls/{pid}").text
    assert (
        c.post(f"/team/polls/{pid}/retire", data={"csrf": csrf(page)}, follow_redirects=False)
        .headers["location"]
        .endswith("done=poll_closed")
    )
    other = next(t for party, t in sent.tokens.items() if party != h.party_id)
    hook = TestClient(world["app"], base_url="https://testserver")
    assert "This poll has closed." in hook.get(f"/s/{other}").text
    bad = hook.post(f"/s/{other}", data={f"q_{qid}": "no"})
    assert bad.status_code == 422 and "closed" in bad.text


def test_team_poll_answered_in_the_console(world):
    c = client(world)
    page = c.get("/team/polls").text
    m = re.search(
        r'action="/team/polls/answer/([0-9a-f-]+)".*?name="(q_[0-9a-f-]+)" '
        r'value="Wednesday"',
        page,
        re.S,
    )
    r = c.post(
        f"/team/polls/answer/{m.group(1)}",
        data={"csrf": csrf(page), m.group(2): "Wednesday"},
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=poll_answered")
    detail = c.get(r.headers["location"]).text
    assert "Wednesday" in detail and "The community&#39;s team" in detail
    assert "monthly team lunch" not in c.get("/team/polls").text.split("Every Poll")[0]


def test_rights_gate_the_polls_screen_but_anyone_answers_from_today(world):
    """Roles And Permissions (decision 0040): Polls is a feature with its own rights."""
    c = client(world)
    assert 'href="/team/polls"' in c.get("/team").text
    pid, _ = _poll(
        world,
        "Coffee or tea at the lineup?",
        choices=("Coffee", "Tea"),
        channel="portal",
        kind="team",
    )

    def grant(on: bool):
        with world["plain"].begin() as cx:
            cx.execute(
                text(
                    "UPDATE access.grant g SET enabled = :on FROM access.role r "
                    "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                    "AND g.feature_key = 'insight.polls'"
                ),
                {"on": on},
            )

    grant(False)
    try:
        today = c.get("/team").text
        assert 'href="/team/polls"' not in today
        assert c.get("/team/polls").status_code == 403
        assert c.get(f"/team/polls/{pid}").status_code == 403
        m = re.search(
            r'action="/team/polls/answer/([0-9a-f-]+)">.*?name="(q_[0-9a-f-]+)" value="Tea"',
            today,
            re.S,
        )
        r = c.post(
            f"/team/polls/answer/{m.group(1)}",
            data={"csrf": csrf(today), m.group(2): "Tea", "back": "/team"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == "/team?done=poll_answered"
    finally:
        grant(True)
