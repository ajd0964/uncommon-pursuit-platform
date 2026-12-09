"""The team copilot's brief before an interaction (decision 0058): read from the household's
own record, every line cited, uncited lines dropped, names never sent, nothing kept on the
household, off until switched on. Synthetic community; no outside call."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ai import service as ai
from upp.ai.gateway import Reply
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_ai_copilot"
TEAM = "jordan@kingsbrook.example"
FACTS = [("Balance today: $120.00 owed.", "/s"), ("Open request: porch light.", "/r")]


class Fixed:
    name = "fixed"
    model = "claude-opus-5-5"

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def complete(self, system, prompt):
        self.sent.append(prompt)
        return Reply(self.answer, self.model, 500, 80)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        agreement = s.execute(
            text(
                "SELECT id FROM agreement.agreement WHERE property_id = :p AND type = 'lot_lease' "
                "AND status = 'active' ORDER BY reference LIMIT 1"
            ),
            {"p": result["property"]},
        ).scalar()
    yield {
        "app": create_app(plain, ledger),
        "plain": plain,
        "prop": result["property"],
        "agreement": agreement,
    }
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_insight_is_off_until_switched_on_and_only_for_insight_features(world):
    with Session(world["plain"]) as s:
        with pytest.raises(ai.AIOff):
            ai.insight(s, "A07", world["prop"], "Brief me.", FACTS, engine=Fixed("x [1]"))
        with pytest.raises(ai.AIRefused, match="drafts"):
            ai.insight(s, "A10", world["prop"], "Brief me.", FACTS)


def test_uncited_lines_are_dropped_and_names_never_sent(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A07", world["prop"], "on", "demonstration")
        eng = Fixed("Dana owes $120 [1]\nShe seems upset lately\nPorch light still open [2][9]")
        got = ai.insight(
            s,
            "A07",
            world["prop"],
            "Brief me on Dana Whitfield.",
            [("Dana Whitfield owes $120.00.", "/s"), FACTS[1]],
            names=["Dana Whitfield", "Dana"],
            engine=eng,
            subject=("household", world["agreement"]),
        )
        assert "Dana" not in eng.sent[0]
        assert [c for _, c in got.lines] == [[1], [2]] and got.dropped == 1
        assert got.lines[0][0] == "Dana owes $120"
        row = s.execute(
            text("SELECT status, register_findings FROM ai.action WHERE id = :a"),
            {"a": got.action_id},
        ).one()
        assert row.status == "answered" and row.register_findings == ["Uncited lines dropped: 1"]
        assert got.action_id not in [q["id"] for q in ai.queue(s, [world["prop"]])]
        with pytest.raises(DBAPIError, match="Only a draft"):
            s.execute(
                text(
                    "INSERT INTO ai.review (action_id, decision, final_text, reviewed_by) "
                    "VALUES (:a, 'approved', 'x', 'J')"
                ),
                {"a": got.action_id},
            )
        s.rollback()


def test_brief_on_the_household_screen(world):
    c = client(world)
    home = f"/team/residents/{world['agreement']}"
    r = c.get(home)
    assert r.status_code == 200 and "Before You Speak" in r.text and "switched off" in r.text
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A07", world["prop"], "on", "demonstration")
        s.commit()
    r = c.get(home)
    assert "Brief Me" in r.text
    r = c.post(f"{home}/brief", data={"csrf": csrf(r.text)})
    assert r.status_code == 200
    assert "The Brief" in r.text and "What It Read" in r.text and "Balance today" in r.text
    assert "record 1" in r.text
    r = c.get(home)
    assert "Brief Me Again" in r.text
    with Session(world["plain"]) as s:
        row = s.execute(
            text(
                "SELECT status, subject_kind, engine FROM ai.action "
                "WHERE feature_code = 'A07' ORDER BY seq DESC LIMIT 1"
            )
        ).one()
    assert (row.status, row.subject_kind, row.engine) == ("answered", "household", "demonstration")


def test_catalog_guards_the_brief():
    from upp.access.catalog import guard_for

    assert guard_for("/team/residents/x/brief", "POST") == ("ai.copilot", "AE")


def test_ask_answers_only_from_governed_figures(world):
    c = client(world)
    r = c.get("/team/ask")
    assert r.status_code == 200 and "Ask The Record" in r.text and "switched off" in r.text
    with Session(world["plain"]) as s:
        ai.set_switch(s, "A49", world["prop"], "on", "demonstration")
        s.commit()
    r = c.get("/team/ask")
    token = csrf(r.text)
    r = c.post("/team/ask", data={"csrf": token, "question": "What is owed in total?"})
    assert r.status_code == 200
    assert "The Answer" in r.text and "The Figures It Read" in r.text
    assert "Balance owed by households, in total" in r.text and "figure 1" in r.text
    with Session(world["plain"]) as s:
        row = s.execute(
            text(
                "SELECT status, output_text FROM ai.action "
                "WHERE feature_code = 'A49' ORDER BY seq DESC LIMIT 1"
            )
        ).one()
    assert row.status == "answered" and "[1]" in row.output_text


def test_ask_needs_a_question(world):
    c = client(world)
    token = csrf(c.get("/team/ask").text)
    assert c.post("/team/ask", data={"csrf": token, "question": " "}).status_code == 400


def test_governed_figures_name_their_screen(world):
    from upp.ai import figures
    from upp.web.team import NAV_COUNTS_SQL

    assert all(href.startswith("/team/") for _, _, href in figures.COUNTS)
    # Every governed count is one the console already computes.
    assert all(f"AS {key}" in NAV_COUNTS_SQL for key, _, _ in figures.COUNTS)
