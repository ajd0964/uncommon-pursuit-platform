"""Service intake from any channel (decision 0065, register A28): a need is kept in the
person's words with the time it reached us; a named person files it as a request whose clock
runs from arrival, or closes it with the reason; AI proposes only when switched on, never
sees names, and never sees safety, health, accommodation, fair housing, legal or welfare
words. Synthetic community; no outside call."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ai import intake as proposals
from upp.ai import service as ai
from upp.ai.gateway import Reply
from upp.db import set_context
from upp.ledger import ledger_engine
from upp.service import intake
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_ai_intake"
TEAM = "jordan@kingsbrook.example"


class Fixed:
    name = "fixed"
    model = "claude-opus-5-5"

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def complete(self, system, prompt):
        self.sent.append(prompt)
        return Reply(self.answer, self.model, 300, 40)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        row = s.execute(
            text(
                "SELECT a.id, p.id AS party, p.given_name, p.family_name "
                "FROM agreement.agreement a JOIN agreement.agreement_party ap "
                "ON ap.agreement_id = a.id AND ap.role = 'lessee' "
                "JOIN identity.party p ON p.id = ap.party_id WHERE a.property_id = :p "
                "AND a.type = 'lot_lease' AND a.status = 'active' ORDER BY a.reference LIMIT 1"
            ),
            {"p": result["property"]},
        ).first()
    yield {
        "app": create_app(plain, ledger),
        "plain": plain,
        "prop": result["property"],
        "agreement": row.id,
        "party": row.party,
        "name": f"{row.given_name} {row.family_name}",
    }
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def _record(s, world, words, *, hours_ago=3, **kw):
    set_context(s, actor="Test Person")
    iid = intake.record(
        s,
        property_id=world["prop"],
        channel=kw.pop("channel", "text"),
        their_words=words,
        received_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        agreement_id=kw.pop("agreement_id", world["agreement"]),
        **kw,
    )
    return intake.get(s, iid)


def test_a_proposal_reads_three_lines_and_refuses_an_unknown_category():
    cat, summ, ask, problems = proposals.parse(
        "Category: routine_maintenance\nSummary: Kitchen sink leaks under the cabinet\nAsk: none"
    )
    assert (cat, summ, ask, problems) == (
        "routine_maintenance",
        "Kitchen sink leaks under the cabinet",
        None,
        [],
    )
    cat, _, _, problems = proposals.parse("Category: eviction\nSummary: x\nAsk: Is it wet?")
    assert cat is None and problems


def test_filed_request_keeps_their_words_and_its_clock_runs_from_arrival(world):
    with Session(world["plain"]) as s:
        n = _record(s, world, "The porch light by my door is out again.")
        assert proposals.propose(s, n) is None  # A28 off: intake goes on without AI
        issue_id = intake.file_request(
            s, n["id"], category="routine_maintenance", summary="Porch light out"
        )
        issue = (
            s.execute(text("SELECT * FROM service.service_issue WHERE id = :i"), {"i": issue_id})
            .mappings()
            .one()
        )
        assert issue["reported_at"] == n["received_at"]
        assert issue["their_words"] == n["their_words"]
        assert issue["channel"] == "text" and issue["party_id"] == world["party"]
        assert issue["response_due"] is not None
        with pytest.raises(intake.IntakeRefused, match="already decided"):
            intake.close(s, n["id"], "not_service")
        with pytest.raises(DBAPIError), s.begin_nested():
            s.execute(
                text("UPDATE service.intake SET their_words = 'x' WHERE id = :i"),
                {"i": n["id"]},
            )
        s.rollback()


def test_close_needs_a_reason_and_a_named_person(world):
    with Session(world["plain"]) as s:
        n = _record(s, world, "Thank you for fixing the gate so fast.")
        with pytest.raises(intake.IntakeRefused):
            intake.close(s, n["id"], "")
        intake.close(s, n["id"], "not_service")
        assert intake.get(s, n["id"])["decided_by"] == "Test Person"
        s.rollback()


def test_proposal_never_sees_names_and_its_review_follows_the_filing(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A28", world["prop"], "on", "demonstration")
        n = _record(s, world, f"Hi, it's {world['name']}. The kitchen sink is leaking.")
        eng = Fixed("Category: routine_maintenance\nSummary: Kitchen sink leaking\nAsk: none")
        p = proposals.propose(s, n, names=[world["name"]], engine=eng)
        assert p.status == "drafted" and p.category == "routine_maintenance"
        assert world["name"] not in eng.sent[0] and "[PERSON 1]" in eng.sent[0]
        # Intake proposals are decided on the intake screen, not the general queue.
        assert all(q["id"] != p.action_id for q in ai.queue(s, [world["prop"]]))
        proposals.settle(s, n["id"], category="routine_maintenance", summary="Sink leak, kitchen")
        intake.file_request(s, n["id"], category="routine_maintenance", summary="Sink leak")
        got = proposals.proposal_for(s, n["id"])
        assert got.decided == "edited"
        s.rollback()


def test_safety_words_go_to_a_person_with_no_model_call(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A28", world["prop"], "on", "demonstration")
        n = _record(s, world, "I smell gas near the water heater.")
        eng = Fixed("Category: other\nSummary: x\nAsk: none")
        p = proposals.propose(s, n, engine=eng)
        assert p.status == "escalated" and p.escalation == "Safety" and eng.sent == []
        s.rollback()


def test_demonstration_engine_proposes_end_to_end(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A28", world["prop"], "on", "demonstration")
        n = _record(s, world, "My package was left at the office. Can someone hold it?")
        p = proposals.propose(s, n)
        assert p.status == "drafted" and p.category == "package"
        assert p.summary.startswith("My package was left")
        s.rollback()


def test_team_writes_one_down_files_it_and_the_rail_counts_it(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A28", world["prop"], "on", "demonstration")
        set_context(s, actor="Test Person")
        mid = s.execute(
            text(
                "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
                "direction, purpose, from_value, body, status) VALUES (:p, :party, :a, 'sms', "
                "'in', 'account', '+15555550100', 'The screen door is broken off its hinge.', "
                "'received') RETURNING id"
            ),
            {"p": world["prop"], "party": world["party"], "a": world["agreement"]},
        ).scalar_one()
        s.commit()
    c = client(world)
    r = c.get(f"/team/intake/new?message={mid}")
    assert r.status_code == 200 and "screen door is broken" in r.text
    r = c.post(
        "/team/intake",
        data={
            "csrf": csrf(r.text),
            "message": str(mid),
            "their_words": "The screen door is broken off its hinge.",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    detail = r.headers["location"]
    r = c.get(detail)
    assert r.status_code == 200 and "Something needs fixing" in r.text
    assert c.get("/team/intake").text.count(detail) >= 1
    r = c.post(
        f"{detail}/file",
        data={
            "csrf": csrf(r.text),
            "category": "routine_maintenance",
            "summary": "Screen door off its hinge",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/team/requests/")
    with Session(world["plain"]) as s:
        sent = s.execute(
            text(
                "SELECT i.reported_at = m.created_at FROM service.service_issue i, "
                "comms.message m WHERE m.id = :m AND i.their_words = m.body"
            ),
            {"m": mid},
        ).scalar()
        assert sent is True
        ai.set_switch(s, "A28", world["prop"], "off", "test over")
        s.commit()
