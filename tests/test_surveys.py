"""Resident and guest surveys (decision 0039): the standard set, the builder, sending what is
owed under the opt-outs, answering by link or in the portal, follow-ups below the standard
and the invitation to review, and the household timeline. Synthetic community only."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.comms.providers import Sender
from upp.ledger import ledger_engine
from upp.service.service import report_issue, resolve
from upp.survey import service as sv
from upp.survey import standard as std
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_surveys"
TEAM = "jordan@kingsbrook.example"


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


def _fresh(world, n: int = 0, *, never_invited: bool = False) -> dict:
    """A current household that has not answered a survey (or never been invited one)."""
    # Polls (decision 0045) are not surveys here.
    answered = "" if never_invited else " JOIN survey.response r ON r.invitation_id = i.id"
    with Session(world["plain"]) as s:
        r = (
            s.execute(
                text(
                    sv.LESSEES + f" AND NOT EXISTS (SELECT 1 FROM survey.invitation i{answered} "
                    "WHERE i.party_id = ap.party_id AND i.reason <> 'poll') "
                    "ORDER BY a.reference DESC, ap.id "
                    "OFFSET :n LIMIT 1"
                ),
                {"p": world["prop"], "n": n},
            )
            .mappings()
            .one()
        )
        return dict(r)


def _invite(world, kind: str, person: dict, key: str | None = None) -> sv.Sent:
    with Session(world["plain"]) as s:
        survey = dict(
            s.execute(
                text(
                    "SELECT * FROM survey.survey WHERE property_id = :p AND kind = :k "
                    "AND status = 'live'"
                ),
                {"p": world["prop"], "k": kind},
            )
            .mappings()
            .one()
        )
        out = sv.invite(
            s,
            Sender(),
            survey_row=survey,
            community="Kingsbrook Estates",
            agreement_id=person["agreement_id"],
            party_id=person["party_id"],
            given_name=person["given"],
            reason=kind if kind != "custom" else "manual",
            subject_key=key or str(uuid.uuid4()),
            subject_id=None,
            today=date.today(),
            base_url="https://testserver",
        )
        s.commit()
        return out


def _questions(world, invitation_id) -> list[dict]:
    with Session(world["plain"]) as s:
        return [
            dict(r)
            for r in s.execute(
                text(
                    "SELECT q.* FROM survey.question q JOIN survey.invitation i "
                    "ON i.survey_id = q.survey_id WHERE i.id = :i ORDER BY q.position"
                ),
                {"i": invitation_id},
            ).mappings()
        ]


def _answers(qs, *, nps="10", rating="5", confirm="yes") -> dict:
    out = {}
    for q in qs:
        v = {"nps": nps, "csat": rating, "confirm": confirm, "choice": None, "text": None}
        value = v[q["kind"]] if q["kind"] != "choice" else q["choices"][0]
        if value is not None:
            out[f"q_{q['id']}"] = value
    return out


# The overview -------------------------------------------------------------------------------


def test_overview_shows_figures_follow_ups_and_the_standard_set(world):
    c = client(world)
    page = c.get("/team/surveys").text
    assert '<h1 class="serif">Surveys</h1>' in page
    for label in (
        "Net Promoter Score",
        "Resolved to Their Satisfaction",
        "Rated 4 or 5",
        "Response Rate",
        "Follow-Ups Owed",
        "Ready to Invite a Review",
    ):
        assert label in page  # fmt: skip
    for s in std.STANDARD_SURVEYS:
        assert s.name in page
    assert "Waits on guest stays" in page
    assert "In person or by phone, never automated" in page
    # The rail and the community's tabs lead here.
    assert 'href="/team/surveys"' in c.get("/team").text
    assert '<a href="/team/surveys">Surveys' in c.get("/team/community").text


def test_standard_questions_name_their_standard_and_signature(world):
    for s in std.STANDARD_SURVEYS:
        for q in s.questions:
            assert q.standard is None or q.standard in std.STANDARD_WORDS
            assert q.signature is None or q.signature in std.SIGNATURE_WORDS
    assert std.STANDARD_BY_KIND["service"].questions[0].prompt == (
        "Is it resolved to your satisfaction?"
    )  # D02 §06, the Recovery Sequence's own words
    c = client(world)
    with Session(world["plain"]) as s:
        sid = s.execute(
            text("SELECT id FROM survey.survey WHERE kind = 'annual' AND status = 'live'")
        ).scalar_one()
    page = c.get(f"/team/surveys/{sid}").text
    assert "Evidence for The Standard Is Alive" in page
    assert "Standard 5, Own It Completely" in page
    assert "never change" in page  # a published survey is locked


# The builder ---------------------------------------------------------------------------------


def test_build_publish_and_revise_a_survey(world):
    c = client(world)
    token = csrf(c.get("/team/surveys").text)
    r = c.post("/team/surveys/new", data={"csrf": token, "name": "Pool Hours"},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    url = r.headers["location"]
    sid = url.rsplit("/", 1)[1]
    bad = c.post(f"{url}/publish", data={"csrf": token})
    assert bad.status_code == 422 and "at least one question" in bad.text
    for kind, prompt, choices in (
        ("nps", "How likely are you to recommend us?", ""),
        ("choice", "Which hours suit you?", "Mornings\nEvenings\nWeekends"),
        ("text", "Anything else?", ""),
    ):
        ok = c.post(
            f"{url}/questions",
            data={"csrf": token, "kind": kind, "prompt": prompt, "choices": choices,
                  "required": "yes", "standard": "3", "signature": "clock"},
            follow_redirects=False,
        )  # fmt: skip
        assert ok.status_code == 303, ok.text
    twice = c.post(f"{url}/questions", data={"csrf": token, "kind": "nps", "prompt": "Again?"})
    assert twice.status_code == 422 and "once" in twice.text
    one = c.post(f"{url}/questions", data={"csrf": token, "kind": "choice", "prompt": "Pick",
                                           "choices": "Only one"})  # fmt: skip
    assert one.status_code == 422 and "two to eight" in one.text
    with Session(world["plain"]) as s:
        last = s.execute(
            text("SELECT id FROM survey.question WHERE survey_id = :s AND position = 3"),
            {"s": sid},
        ).scalar_one()
    c.post(f"{url}/questions/{last}/up", data={"csrf": token})
    page = c.get(url).text
    assert page.index("Anything else?") < page.index("Which hours suit you?")
    assert c.post(f"{url}/publish", data={"csrf": token}, follow_redirects=False).status_code == 303
    # Published words and questions never change, in the database too.
    locked = c.post(f"{url}/words", data={"csrf": token, "name": "Renamed"})
    assert locked.status_code == 422
    with Session(world["plain"]) as s:
        with pytest.raises(DBAPIError):
            s.execute(text("UPDATE survey.question SET prompt = 'x' WHERE id = :q"), {"q": last})
        s.rollback()
        with pytest.raises(DBAPIError):
            s.execute(text("DELETE FROM survey.survey WHERE id = :s"), {"s": sid})
        s.rollback()
    rev = c.post(f"{url}/revise", data={"csrf": token}, follow_redirects=False)
    assert rev.status_code == 303 and rev.headers["location"] != url
    assert "Revises" in c.get(rev.headers["location"]).text


def test_publishing_a_revision_replaces_the_live_survey(world):
    c = client(world)
    with Session(world["plain"]) as s:
        old = s.execute(
            text("SELECT id FROM survey.survey WHERE kind = 'renewal' AND status = 'live'")
        ).scalar_one()
    token = csrf(c.get(f"/team/surveys/{old}").text)
    new = c.post(f"/team/surveys/{old}/revise", data={"csrf": token}, follow_redirects=False)
    url = new.headers["location"]
    c.post(f"{url}/words", data={"csrf": token, "name": "Before Your Renewal", "intro": "Hello"})
    assert c.post(f"{url}/publish", data={"csrf": token}, follow_redirects=False).status_code == 303
    with Session(world["plain"]) as s:
        rows = dict(
            s.execute(text("SELECT name, status FROM survey.survey WHERE kind = 'renewal'")).all()
        )
    assert rows["Before Your Renewal"] == "live"
    assert rows["Before We Talk About Your Renewal"] == "retired"


# Sending -------------------------------------------------------------------------------------


def test_run_sends_what_is_owed_once_under_the_opt_outs(world):
    today = date.today()
    with Session(world["plain"]) as s:
        # A move-in on day 6, a service request resolved an hour ago, a lease ending in 100
        # days: each owed a survey.
        mover, fixer, renewer = (_fresh(world, n, never_invited=True) for n in (0, 1, 2))
        # The move-in punch list is complete, so the keys (and the move-in) may be recorded.
        s.execute(
            text(
                "INSERT INTO service.inspection (property_id, space_id, agreement_id, kind, "
                "completed_at, items_total, items_complete) SELECT a.property_id, x.space_id, "
                "a.id, 'move_in_punch_list', now(), 1, 1 FROM agreement.agreement a "
                "JOIN agreement.agreement_space x ON x.agreement_id = a.id WHERE a.id = :a "
                "LIMIT 1"
            ),
            {"a": mover["agreement_id"]},
        )
        s.execute(
            text(
                "INSERT INTO agreement.move_event (agreement_id, kind, occurs_on) "
                "VALUES (:a, 'move_in', :d)"
            ),
            {"a": mover["agreement_id"], "d": today - timedelta(days=6)},
        )
        issue = report_issue(
            s,
            property_id=world["prop"],
            category="routine_maintenance",
            channel="phone",
            summary="Gate latch sticks",
            party_id=fixer["party_id"],
            agreement_id=fixer["agreement_id"],
            reported_at=datetime.now(UTC) - timedelta(hours=3),
        )
        resolve(s, issue.id, note="Latch replaced")
        s.execute(
            text(
                "INSERT INTO agreement.term_version (agreement_id, version, kind, term) "
                "SELECT :a, max(version) + 1, 'renewal', daterange(:start, :end) "
                "FROM agreement.term_version WHERE agreement_id = :a"
            ),
            {"a": renewer["agreement_id"], "start": today - timedelta(days=265),
             "end": today + timedelta(days=100)},
        )  # fmt: skip
        # The renewing resident opted out of surveys by email, so it goes by text.
        s.execute(
            text(
                "INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence) "
                "VALUES (:p, 'survey', 'email', false, 'test')"
            ),
            {"p": renewer["party_id"]},
        )
        s.commit()
    c = client(world)
    token = csrf(c.get("/team/surveys").text)
    page = c.post("/team/surveys/run", data={"csrf": token}).text
    assert "sent" in page
    with Session(world["plain"]) as s:
        got = {
            r.party_id: r
            for r in s.execute(
                text(
                    "SELECT i.party_id, i.reason, i.channel::text AS channel, i.subject_id, "
                    "m.purpose FROM survey.invitation i LEFT JOIN comms.message m "
                    "ON m.id = i.message_id WHERE i.party_id = ANY(:p)"
                ),
                {"p": [mover["party_id"], fixer["party_id"], renewer["party_id"]]},
            ).all()
        }
    assert got[mover["party_id"]].reason == "move_in"
    assert got[fixer["party_id"]].reason == "service"
    assert got[fixer["party_id"]].subject_id == issue.id
    assert got[renewer["party_id"]].reason == "renewal"
    assert got[renewer["party_id"]].channel == "sms"
    assert {g.purpose for g in got.values() if g.purpose} == {"survey"}
    # Running again asks no one twice.
    with Session(world["plain"]) as s:
        before = s.execute(text("SELECT count(*) FROM survey.invitation")).scalar()
    c.post("/team/surveys/run", data={"csrf": token})
    with Session(world["plain"]) as s:
        assert s.execute(text("SELECT count(*) FROM survey.invitation")).scalar() == before


def test_quarter_window_and_the_gap_rule():
    assert sv.quarter_key(date(2026, 10, 15)) is None  # the quarter's first month
    assert sv.quarter_key(date(2026, 11, 1)) == ("pulse", "2026-Q4")
    assert sv.quarter_key(date(2027, 2, 3)) == ("annual", "2027-Q1")
    assert std.GAP_DAYS_SERVICE < std.GAP_DAYS


def test_no_channel_allowed_leaves_it_in_the_portal(world):
    person = _fresh(world, 3)
    with Session(world["plain"]) as s:
        for ch in ("email", "sms"):
            s.execute(
                text(
                    "INSERT INTO identity.consent (party_id, purpose, channel, granted, "
                    "evidence) VALUES (:p, 'survey', CAST(:c AS identity.channel), false, 't')"
                ),
                {"p": person["party_id"], "c": ch},
            )
        s.commit()
    out = _invite(world, "pulse", person)
    assert out.delivery == "portal" and "portal" in out.reason


# Answering -----------------------------------------------------------------------------------


def test_answer_by_link_without_signing_in_and_a_low_score_opens_a_follow_up(world):
    person = _fresh(world, 4)
    out = _invite(world, "service", person)
    anon = TestClient(world["app"], base_url="https://testserver")
    page = anon.get(f"/s/{out.token}")
    assert page.status_code == 200 and "Is it resolved to your satisfaction?" in page.text
    assert page.headers["referrer-policy"] == "no-referrer"
    qs = _questions(world, out.invitation_id)
    incomplete = anon.post(f"/s/{out.token}", data={})
    assert incomplete.status_code == 422 and "marked as needed" in incomplete.text
    answers = _answers(qs, rating="2", confirm="no")
    answers[f"q_{qs[-1]['id']}"] = "The leak is still there."
    done = anon.post(f"/s/{out.token}", data=answers, follow_redirects=False)
    assert done.status_code == 303
    thanks = anon.get(done.headers["location"]).text
    assert "Thank you" in thanks
    assert "google" not in thanks.lower()  # never an automated invitation to review (D04 §15)
    again = anon.post(f"/s/{out.token}", data=answers)
    assert again.status_code == 422 and "Thank you" in again.text  # recorded once
    with Session(world["plain"]) as s:
        f = s.execute(
            text(
                "SELECT f.kind, f.reason, f.due_at - f.created_at AS window FROM "
                "survey.follow_up f JOIN survey.response r ON r.id = f.response_id "
                "WHERE r.invitation_id = :i"
            ),
            {"i": out.invitation_id},
        ).one()
    assert f.kind == "recovery" and f.window == timedelta(hours=24)
    assert "Is it resolved to your satisfaction? No" in f.reason
    team = client(world)
    assert person["given"] in team.get("/team").text  # on Today, in Needs You Now
    assert "Survey answer below the standard" in team.get("/team").text
    assert anon.get("/s/not-a-real-token-at-all-0000").status_code == 404


def test_delighted_invites_a_review_only_when_nothing_is_unresolved(world):
    happy, waiting = _fresh(world, 5), _fresh(world, 6)
    with Session(world["plain"]) as s:
        report_issue(
            s,
            property_id=world["prop"],
            category="routine_maintenance",
            channel="phone",
            summary="Porch light out",
            party_id=waiting["party_id"],
            agreement_id=waiting["agreement_id"],
        )
        s.commit()
    kinds = {}
    for person in (happy, waiting):
        out = _invite(world, "pulse", person)
        anon = TestClient(world["app"], base_url="https://testserver")
        r = anon.post(f"/s/{out.token}", data=_answers(_questions(world, out.invitation_id)),
                      follow_redirects=False)  # fmt: skip
        assert r.status_code == 303
        with Session(world["plain"]) as s:
            kinds[person["party_id"]] = s.execute(
                text(
                    "SELECT f.kind FROM survey.follow_up f JOIN survey.response r "
                    "ON r.id = f.response_id WHERE r.invitation_id = :i"
                ),
                {"i": out.invitation_id},
            ).scalar()
    assert kinds[happy["party_id"]] == "review_invite"
    assert kinds[waiting["party_id"]] is None  # never during an unresolved issue (D03 §14)


def test_resident_answers_in_the_portal_and_sees_only_their_own(world):
    login, home = world["logins"][3]
    c = client(world, login)
    page = c.get("/").text
    assert "Quarterly Resident Survey" in page and "Two minutes, when you have them" in page
    inv = re.search(
        r'href="/surveys/([0-9a-f-]{36})">\s*<span class="what"><span class="eyebrow">Two minutes',
        page,
    ).group(1)
    form = c.get(f"/surveys/{inv}").text
    assert "How likely are you to recommend Kingsbrook Estates" in form
    qs = _questions(world, inv)
    data = {"csrf": csrf(form), **_answers(qs, nps="8", rating="4")}
    r = c.post(f"/surveys/{inv}", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert "Thank you" in c.get(f"/surveys/{inv}").text
    assert "Two minutes, when you have them" not in c.get("/").text
    # Another person's invitation is not theirs to open or answer.
    other = _invite(world, "pulse", _fresh(world, 7))
    assert c.get(f"/surveys/{other.invitation_id}").status_code == 404
    assert c.post(f"/surveys/{other.invitation_id}", data=data).status_code == 404
    # The resident can choose to opt out of surveys in the portal.
    assert "Surveys" in c.get("/account").text
    with Session(world["plain"]) as s:
        s.execute(text("SET ROLE upp_app"))
        assert s.execute(text("SELECT count(*) FROM survey.response")).scalar() == 0
        s.execute(text("RESET ROLE"))


def test_close_follow_ups_once_with_what_happened(world):
    with Session(world["plain"]) as s:
        f = s.execute(
            text(
                "SELECT id, response_id FROM survey.follow_up WHERE kind = 'recovery' "
                "AND closed_at IS NULL LIMIT 1"
            )
        ).one()
    c = client(world)
    token = csrf(c.get("/team/surveys").text)
    no_note = c.post(f"/team/surveys/follow-ups/{f.id}/close",
                     data={"csrf": token, "outcome": "resolved"})  # fmt: skip
    assert no_note.status_code == 422 and "note what you did" in no_note.text
    wrong = c.post(f"/team/surveys/follow-ups/{f.id}/close",
                   data={"csrf": token, "outcome": "invited", "note": "x"})  # fmt: skip
    assert wrong.status_code == 422
    ok = c.post(
        f"/team/surveys/follow-ups/{f.id}/close",
        data={"csrf": token, "outcome": "resolved", "note": "Called; plumber back today.",
              "back": f"/team/survey-responses/{f.response_id}"},
        follow_redirects=False,
    )  # fmt: skip
    assert ok.status_code == 303 and ok.headers["location"].startswith("/team/survey-responses/")
    detail = c.get(ok.headers["location"]).text
    assert "Resolved, and they confirmed it" in detail and "plumber back today" in detail
    again = c.post(f"/team/surveys/follow-ups/{f.id}/close",
                   data={"csrf": token, "outcome": "resolved", "note": "x"})  # fmt: skip
    assert again.status_code == 422 and "already closed" in again.text
    with Session(world["plain"]) as s, pytest.raises(DBAPIError):
        s.execute(text("DELETE FROM survey.follow_up WHERE id = :f"), {"f": f.id})


def test_answers_land_on_the_household_timeline(world):
    with Session(world["plain"]) as s:
        a = s.execute(
            text(
                "SELECT r.agreement_id FROM survey.response r JOIN survey.answer x "
                "ON x.response_id = r.id WHERE x.words IS NOT NULL LIMIT 1"
            )
        ).scalar_one()
    c = client(world)
    page = c.get(f"/team/residents/{a}/activity?kind=survey").text
    assert "Survey answered" in page
    assert "/team/survey-responses/" in page


def test_answers_and_invitations_never_change(world):
    with Session(world["plain"]) as s:
        rid = s.execute(text("SELECT id FROM survey.response LIMIT 1")).scalar_one()
        for sql in (
            "UPDATE survey.answer SET score = 10 WHERE response_id = :r",
            "DELETE FROM survey.response WHERE id = :r",
            "UPDATE survey.invitation SET expires_on = current_date + 99 WHERE id = "
            "(SELECT invitation_id FROM survey.response WHERE id = :r)",
        ):
            with pytest.raises(DBAPIError):
                s.execute(text(sql), {"r": rid})
            s.rollback()
