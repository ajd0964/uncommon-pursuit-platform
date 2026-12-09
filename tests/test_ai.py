"""The AI foundation (decision 0054): one gateway, pseudonymized calls, sensitive moments to
a person, a chained append-only ledger, a person's decision on every draft, and kill
switches that start off. Synthetic community and the demonstration engine only; no call
leaves the test."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ai import guard, register_check
from upp.ai import service as ai
from upp.ai.gateway import DemonstrationEngine, Reply
from upp.ai.pseudonym import Pseudonymizer
from upp.ai.register import BY_CODE, REGISTER
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_ai"
TEAM = "jordan@kingsbrook.example"  # Property Manager
DRAFTING = "A10"  # Unified inbox reply suggestions, L1


class Recording:
    """An engine that remembers what it was sent and answers with a fixed draft."""

    name = "recording"
    model = "claude-opus-5-5"

    def __init__(self, answer: str):
        self.answer = answer
        self.sent: list[str] = []

    def complete(self, system: str, prompt: str) -> Reply:
        self.sent.append(prompt)
        return Reply(self.answer, self.model, 1000, 200)


# Units ---------------------------------------------------------------------------------


def test_register_matches_the_strategy():
    assert len(REGISTER) == 55
    levels = [f.level for f in REGISTER]
    assert (
        levels.count("L0"),
        levels.count("L1"),
        levels.count("L2"),
        levels.count("prohibited"),
    ) == (20, 24, 6, 5)
    assert all(re.fullmatch(r"F\d\d\.\d\d( F\d\d\.\d\d)*", f.functions) for f in REGISTER)
    assert all(f.canon for f in REGISTER)


def test_pseudonymizer_round_trip():
    m = Pseudonymizer(names=["Maria Ortega", "Maria"])
    raw = (
        "Maria Ortega (maria@example.com, 616-555-0142) says her card 4111 1111 1111 1111 "
        "and SSN 123-45-6789 are on file. Maria will be home."
    )
    out = m.strip(raw)
    for secret in ("Maria", "Ortega", "maria@example.com", "616-555-0142", "4111", "6789"):
        assert secret not in out
    assert "[PERSON 1]" in out and "[EMAIL 1]" in out and "[PHONE 1]" in out
    assert m.restore(out) == raw


def test_protected_traits_never_reach_the_model():
    kept, dropped = guard.clean_context(
        {
            "site": "114",
            "Race": "x",
            "household_familial_status": "x",
            "source of income": "x",
            "issue": "porch light",
        }
    )
    assert kept == {"site": "114", "issue": "porch light"}
    assert set(dropped) == {"Race", "household_familial_status", "source of income"}


@pytest.mark.parametrize(
    "words,topic",
    [
        ("I smell gas by the shed", "Safety"),
        ("There is mold under the sink", "Health"),
        ("I need a reasonable accommodation for my service animal", "Accommodation"),
        ("This is discrimination", "Fair Housing"),
        ("My lawyer will call", "Legal"),
        ("The porch light is out", None),
        ("Please refire the gasket", None),
    ],
)
def test_sensitive_moments_go_to_a_person(words, topic):
    assert guard.escalation(words) == topic


def test_register_check():
    assert register_check.findings("Your work order has been received. Please be advised!!") == [
        "System phrasing",
        "Formula phrasing",
        "Exclamation",
    ]
    assert register_check.findings("Dear tenant, act now") == [
        "Formula phrasing",
        "Pressure",
        "Tenant",
    ]
    assert (
        register_check.findings(
            "The water is off Tuesday from 9 to 11. I will tell you when it is back."
        )
        == []
    )


def test_cost_from_tokens():
    assert Reply("x", "claude-opus-5-5", 1_000_000, 100_000).cost == Decimal("6")
    assert (
        DemonstrationEngine().complete("s", "Context:\n{}\n\nRequest: say hello").text
        == "Say hello."
    )


# The record -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain, "prop": result["property"]}
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_seeded_and_off_by_default(world):
    with Session(world["plain"]) as s:
        assert s.execute(text("SELECT count(*) FROM ai.feature")).scalar() == 55
        assert not ai.is_on(s, DRAFTING, world["prop"])
        with pytest.raises(ai.AIOff):
            ai.draft(
                s,
                DRAFTING,
                world["prop"],
                "Tell them the water is off Tuesday.",
                engine=DemonstrationEngine(),
            )


def test_prohibited_never_switches_on(world):
    with Session(world["plain"]) as s:
        with pytest.raises(ai.AIRefused):
            ai.set_switch(s, "A35", world["prop"], "on", "try")
        with pytest.raises(DBAPIError, match="Prohibited"):
            s.execute(
                text(
                    "INSERT INTO ai.switch (feature_code, property_id, state, reason) "
                    "VALUES ('A35', :p, 'on', 'x')"
                ),
                {"p": world["prop"]},
            )
        s.rollback()
        with pytest.raises(ai.AIRefused, match="person"):
            ai.draft(s, "A35", world["prop"], "Write a pay-or-quit note.")


def test_draft_is_pseudonymized_recorded_and_reviewed(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        assert ai.is_on(s, DRAFTING, world["prop"])
        eng = Recording("Hello [PERSON 1], the porch light at your home is fixed today.")
        got = ai.draft(
            s,
            DRAFTING,
            world["prop"],
            "Tell Dana Whitfield the porch light is fixed today.",
            context={"site": "114", "race": "never sent", "email": "dana@example.com"},
            names=["Dana Whitfield"],
            engine=eng,
        )
        assert got.status == "drafted" and got.dropped == ["race"]
        assert "Dana" not in eng.sent[0] and "dana@example.com" not in eng.sent[0]
        assert "never sent" not in eng.sent[0]
        assert got.text.startswith("Hello Dana Whitfield,")
        row = (
            s.execute(text("SELECT * FROM ai.action WHERE id = :a"), {"a": got.action_id})
            .mappings()
            .one()
        )
        assert row["prompt_id"] and row["tokens_in"] == 1000 and row["cost_usd"] == Decimal("0.008")
        assert row["input_digest"] != "" and "porch" not in row["input_digest"]

        assert [q["id"] for q in ai.queue(s, [world["prop"]])] == [got.action_id]
        # A decision needs a named person.
        with pytest.raises(DBAPIError, match="reviewed_by"):
            ai.review(s, got.action_id, "approved")
        s.rollback()
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        got = ai.draft(
            s,
            DRAFTING,
            world["prop"],
            "Tell Dana the porch light is fixed.",
            names=["Dana"],
            engine=eng,
        )
        s.execute(text("SELECT set_config('upp.actor', 'Jordan Reyes', true)"))
        ai.review(s, got.action_id, "edited", "Dana, the porch light is fixed. Jordan")
        assert ai.queue(s, [world["prop"]]) == []
        with pytest.raises(DBAPIError):
            ai.review(s, got.action_id, "approved")
        s.rollback()


def test_escalation_makes_no_call(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        eng = Recording("never")
        got = ai.draft(
            s, DRAFTING, world["prop"], "Reply to: I smell gas near my water heater", engine=eng
        )
        assert got.status == "escalated" and got.escalation == "Safety" and eng.sent == []
        with pytest.raises(DBAPIError, match="Only a draft"):
            s.execute(
                text(
                    "INSERT INTO ai.review (action_id, decision, final_text) "
                    "VALUES (:a, 'approved', 'x')"
                ),
                {"a": got.action_id},
            )
        s.rollback()


def test_ledger_is_append_only_and_chained(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        for n in range(3):
            ai.draft(
                s,
                DRAFTING,
                world["prop"],
                f"Say thank you number {n}.",
                engine=DemonstrationEngine(),
            )
        s.commit()
        assert ai.broken_link(s) is None
        aid = s.execute(text("SELECT id FROM ai.action ORDER BY seq DESC LIMIT 1")).scalar()
        for sql in (
            "UPDATE ai.action SET output_text = 'changed' WHERE id = :a",
            "DELETE FROM ai.action WHERE id = :a",
        ):
            with pytest.raises(DBAPIError):
                s.execute(text(sql), {"a": aid})
            s.rollback()
        # A row altered behind the triggers' back is found.
        s.execute(text("ALTER TABLE ai.action DISABLE TRIGGER action_append_only"))
        s.execute(text("UPDATE ai.action SET output_text = 'tampered' WHERE id = :a"), {"a": aid})
        assert ai.broken_link(s) is not None
        s.rollback()


def test_switches_stop_all_and_every_property(world):
    p = world["prop"]
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, p, "on", "x")
        ai.set_switch(s, None, None, "off", "incident drill")
        assert not ai.is_on(s, DRAFTING, p)
        ai.set_switch(s, None, None, "on", "drill over")
        assert ai.is_on(s, DRAFTING, p)
        ai.set_switch(s, DRAFTING, None, "off", "paused everywhere")
        assert not ai.is_on(s, DRAFTING, p)
        assert ai.switches(s, p)["features"][DRAFTING]["everywhere"]["state"] == "off"
        s.rollback()


def test_insight_features_do_not_draft(world):
    with Session(world["plain"]) as s, pytest.raises(ai.AIRefused, match="does not draft"):
        ai.draft(s, "A07", world["prop"], "Brief me.")


# Screens --------------------------------------------------------------------------------


def test_drafts_screen_and_review(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        got = ai.draft(
            s,
            DRAFTING,
            world["prop"],
            "Tell them the pool opens at nine.",
            engine=DemonstrationEngine(),
        )
        s.commit()
    c = client(world)
    r = c.get("/team/ai")
    assert r.status_code == 200
    assert "AI Drafts For Review" in r.text and "Tell them the pool opens at nine." in r.text
    assert "Ledger verified" in r.text and 'href="/team/ai"' in r.text
    r = c.post(
        f"/team/ai/{got.action_id}/review",
        data={"csrf": csrf(r.text), "decision": "approved", "final_text": "ignored"},
    )
    assert r.status_code == 200 and "ready to send in your name" in r.text
    with Session(world["plain"]) as s:
        row = s.execute(
            text("SELECT decision, final_text, reviewed_by FROM ai.review WHERE action_id = :a"),
            {"a": got.action_id},
        ).one()
    assert row.decision == "approved" and row.final_text.startswith("Tell them the pool")
    assert row.reviewed_by


def test_controls_screen_manager_stops_but_does_not_start(world):
    c = client(world)
    r = c.get("/team/ai/controls")
    assert r.status_code == 200
    assert "AI Controls And Register" in r.text and "Candidate screening" in r.text
    token = csrf(r.text)
    r = c.post(
        "/team/ai/controls/switch",
        data={"csrf": token, "feature": "A28", "state": "on", "where": "here", "reason": "try"},
    )
    assert r.status_code == 403
    r = c.post(
        "/team/ai/controls/switch",
        data={"csrf": token, "state": "off", "where": "here", "reason": "pause"},
    )
    assert r.status_code == 200 and "All AI is stopped" in r.text
    with Session(world["plain"]) as s:
        assert not ai.is_on(s, DRAFTING, world["prop"])
        ai.set_switch(s, None, world["prop"], "on", "pause over")
        s.commit()


def test_feature_codes_in_catalog():
    from upp.access.catalog import BY_KEY, guard_for

    assert BY_KEY["ai.review"].route == "/team/ai"
    assert guard_for("/team/ai/controls", "GET") == ("admin.ai", "V")
    assert guard_for("/team/ai", "GET") == ("ai.review", "V")
    assert BY_CODE["A05"].pr == "AI-1"


# Fair housing wording guard on every draft (decision 0054, after decision 0053) ----------


def test_held_wording_never_reaches_the_queue(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        eng = Recording("A quiet street, perfect for young professionals, no children.")
        got = ai.draft(s, DRAFTING, world["prop"], "Describe the community.", engine=eng)
        assert got.status == "refused" and got.text is None
        assert got.escalation.startswith("Held for fair housing.")
        assert got.action_id not in [q["id"] for q in ai.queue(s, [world["prop"]])]
        logged = s.execute(
            text(
                "SELECT outcome FROM fairhousing.wording_check WHERE property_id = :p "
                "ORDER BY checked_at DESC LIMIT 1"
            ),
            {"p": world["prop"]},
        ).scalar()
        assert logged == "held"
        s.rollback()


def test_flagged_wording_is_shown_to_the_reviewer(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        eng = Recording("Your new home is ready. Please note there are no pets in the clubhouse.")
        got = ai.draft(s, DRAFTING, world["prop"], "Welcome the household.", engine=eng)
        assert got.status == "drafted"
        assert any(f.startswith("Fair housing:") for f in got.findings)
        s.rollback()


def test_an_edit_that_adds_held_wording_is_refused(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        got = ai.draft(
            s, DRAFTING, world["prop"], "Say the pool opens at nine.", engine=DemonstrationEngine()
        )
        s.execute(text("SELECT set_config('upp.actor', 'Jordan Reyes', true)"))
        with pytest.raises(ai.AIRefused, match="Held for fair housing"):
            ai.review(
                s,
                got.action_id,
                "edited",
                "The pool opens at nine. Perfect for young professionals, no children.",
            )
        s.rollback()


def test_fair_housing_field_list_is_honoured():
    kept, dropped = guard.clean_context({"Section 8": "yes", "pronouns": "x", "site": "1"})
    assert kept == {"site": "1"} and set(dropped) == {"Section 8", "pronouns"}


def test_draft_needs_a_known_surface(world):
    with Session(world["plain"]) as s:
        ai.set_switch(s, DRAFTING, world["prop"], "on", "demonstration")
        with pytest.raises(ai.AIRefused, match="where"):
            ai.draft(
                s,
                DRAFTING,
                world["prop"],
                "Say hi.",
                surface="billboard",
                engine=DemonstrationEngine(),
            )
        s.rollback()
