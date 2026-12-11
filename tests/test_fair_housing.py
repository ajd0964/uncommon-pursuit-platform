"""Fair housing guardrails (decision 0053): the wording check on everything published, the
accommodation log routed to the Principal with a 10-day response date, assistance animals
apart from pets, housing-for-older-persons verification, screening criteria, training and
no protected characteristic recorded on a person. Synthetic community only."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.fairhousing import service as fh
from upp.fairhousing import wording
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_fair_housing"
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
        "ledger": ledger,
        "prop": result["property"],
        "logins": [login for login, _ in result["logins"]],
        "people": [h.party_id for _, h in result["logins"]],
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def q(world, sql, **p):
    with Session(world["plain"]) as s:
        return s.execute(text(sql), p).all()


def swap(world, a, b):
    with world["plain"].begin() as cx:
        cx.execute(
            text(
                "UPDATE access.assignment SET role_id = (SELECT id FROM access.role "
                "WHERE key = :b) WHERE role_id = (SELECT id FROM access.role WHERE key = :a)"
            ),
            {"a": a, "b": b},
        )


# The wording check ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "words,code",
    [
        ("No lifeguard on duty. Children under 14 with an adult.", "children_supervised"),
        ("Kids must be accompanied by a parent at all times", "children_supervised"),
        ("Adults only at the clubhouse after 8", "children_limited"),
        ("Perfect for young professionals", "household_preference"),
        ("A quiet 55 and over community", "age_qualified"),
        ("Applicants must be over 25", "age_limit"),
        ("English only, please", "race_origin"),
        ("A Christian community", "religion"),
        ("Ladies swim only on Tuesdays", "sex"),
        ("No wheelchairs on the deck", "disability"),
        ("No Section 8", "source_of_income"),
        ("We do not accept vouchers", "source_of_income"),
    ],
)
def test_wording_holds_what_the_law_forbids(words, code):
    found = wording.check(words)
    assert found and found[0].severity == wording.HELD and found[0].code == code


@pytest.mark.parametrize(
    "words",
    [
        "Family room, master bedroom and a great view.",
        "Wheelchair accessible entry; walk to the bus stop.",
        "Swimmers who cannot swim stay with a swimmer who can. No glass in the pool area.",
        "Church bake sale at the clubhouse on Saturday.",
        "Grandchildren are welcome at the pool.",
        "No pets; assistance animals are always welcome.",
    ],
)
def test_wording_passes_descriptions_of_homes_and_places(words):
    assert wording.check(words) == []


def test_wording_flags_lawful_words_reviews_look_at():
    found = wording.check("No pets. No felons.")
    assert {f.code for f in found} == {"no_pets", "criminal_bar"}
    assert all(f.severity == wording.FLAGGED for f in found)
    assert wording.check("A 55 and over community", age_qualified=True) == []


def test_protected_field_names():
    for name in ("Date of Birth", "Primary Language ", "SSI Payment", "Race", "Ethnicity",
                 "Marital Status", "Number of Children", "Disability", "Voucher #"):  # fmt: skip
        assert wording.protected_field(name), name
    for name in ("Driver's License #", "Insurance Co", "Mortgage Company", "Vehicle"):
        assert not wording.protected_field(name), name
    with pytest.raises(fh.FairHousingRefused, match="protects"):
        fh.refuse_protected_field("Date of Birth")


def test_income_counts_every_source_and_the_residents_share_only():
    # $1,200 rent, $900 paid by a voucher: the test applies to the $300 share.
    assert fh.income_qualifies(rent=1200, monthly_income=800, subsidy=900, multiple=2.5)
    assert not fh.income_qualifies(rent=1200, monthly_income=800, subsidy=0, multiple=2.5)


# No protected characteristic on a person -----------------------------------------------------

# Columns whose names match the protected-field pattern and why each is lawful.
ALLOWED = {
    ("inventory", "property_profile", "age_qualified"): "community-level 55-and-over status",
    ("inventory", "site_plan", "height"): "the drawing's height, not a person's",
}
PERSON_SCHEMAS = ("identity", "agreement", "fairhousing", "survey", "comms", "digest",
                  "frontdesk", "reputation", "service", "amenity", "inventory",
                  "leasing")  # fmt: skip


def test_no_column_records_a_protected_characteristic(world):
    rows = q(
        world,
        "SELECT table_schema, table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = ANY(:s)",
        s=list(PERSON_SCHEMAS),
    )
    bad = [
        (r.table_schema, r.table_name, r.column_name)
        for r in rows
        if wording.protected_field(r.column_name)
        and (r.table_schema, r.table_name, r.column_name) not in ALLOWED
    ]
    assert bad == [], f"protected characteristic recorded: {bad}"


# Accommodation requests ----------------------------------------------------------------------


def test_response_date_is_ten_days_rolled_past_a_weekend(world):
    prop = world["prop"]
    # 2026-12-02 is a Wednesday: + 10 = Saturday 12 December, rolled to Monday 14.
    got = q(world, "SELECT fairhousing.due_on(:p, '2026-12-02 15:00+00')", p=prop)[0][0]
    assert got == date(2026, 12, 14)
    got = q(world, "SELECT fairhousing.due_on(:p, '2026-12-04 15:00+00')", p=prop)[0][0]
    assert got == date(2026, 12, 14)  # Friday + 10 = Monday


def test_resident_asks_in_the_portal_and_the_principal_decides(world):
    me = world["logins"][2]
    r = client(world, me)
    page = r.get("/accommodation").text
    assert "Ask for an Accommodation" in page and "never need to explain a diagnosis" in page
    sent = r.post(
        "/accommodation",
        data={"csrf": csrf(page), "kind": "accommodation",
              "asked": "A parking space nearer my door; walking far is hard for me."},
        follow_redirects=False,
    )  # fmt: skip
    assert sent.status_code == 303
    assert "We will answer by" in r.get("/accommodation").text
    rid = q(world, "SELECT id FROM fairhousing.request WHERE party_id = :p",
            p=world["people"][2])[0][0]  # fmt: skip

    t = client(world)  # the General Manager: sees the log, records steps, does not decide
    overview = t.get("/team/fair-housing").text
    assert "Reasonable Accommodation Log" in overview and "parking" not in overview
    detail = t.get(f"/team/fair-housing/requests/{rid}").text
    assert "A parking space nearer my door" in detail and "The Principal decides" in detail
    refused = t.post(
        f"/team/fair-housing/requests/{rid}/decide",
        data={"csrf": csrf(detail), "status": "granted", "decision": "Yes."},
    )
    assert refused.status_code == 403
    ok = t.post(f"/team/fair-housing/requests/{rid}/step",
                data={"csrf": csrf(detail), "step": "counsel_told", "on": "2026-12-08"},
                follow_redirects=False)  # fmt: skip
    assert ok.status_code == 303

    swap(world, "property_manager", "principal")
    try:
        p = client(world)
        detail = p.get(f"/team/fair-housing/requests/{rid}").text
        assert "Record The Decision" in detail
        no = p.post(
            f"/team/fair-housing/requests/{rid}/decide",
            data={
                "csrf": csrf(detail),
                "status": "denied",
                "ground": "undue_burden",
                "decision": "We cannot reserve a space for one household here.",
            },
        )
        assert no.status_code == 422 and "Talk it through" in no.text
        for step in ("interactive", "counsel_reviewed"):
            p.post(
                f"/team/fair-housing/requests/{rid}/step",
                data={"csrf": csrf(detail), "step": step, "on": "2026-12-08"},
            )
        yes = p.post(
            f"/team/fair-housing/requests/{rid}/decide",
            data={"csrf": csrf(detail), "status": "granted",
                  "decision": "Space 4, beside your home, is reserved for you from Monday."},
            follow_redirects=False,
        )  # fmt: skip
        assert yes.status_code == 303
    finally:
        swap(world, "principal", "property_manager")
    row = q(world, "SELECT status, decided_by FROM fairhousing.request WHERE id = :r", r=rid)[0]
    assert row.status == "granted" and row.decided_by
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="decided request"):
        s.execute(text("UPDATE fairhousing.request SET decision = 'No.' WHERE id = :r"),
                  {"r": rid})  # fmt: skip
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="never deleted"):
        s.execute(text("DELETE FROM fairhousing.request WHERE id = :r"), {"r": rid})
    assert "Space 4" in r.get("/accommodation").text


def test_anyone_at_the_property_records_a_request_but_the_log_is_restricted(world):
    swap(world, "property_manager", "leasing_consultant")
    try:
        c = client(world)
        page = c.get("/team/fair-housing/requests/new")
        assert page.status_code == 200 and "Any words count" in page.text
        sent = c.post(
            "/team/fair-housing/requests/new",
            data={"csrf": csrf(page.text), "name": "A visitor on a tour", "kind": "animal",
                  "channel": "in_person", "asked": "Asked whether her dog that helps her "
                  "can live with her."},
            follow_redirects=False,
        )  # fmt: skip
        assert sent.status_code == 303 and "done=fh_recorded" in sent.headers["location"]
        assert c.get("/team/fair-housing").status_code == 403
    finally:
        swap(world, "leasing_consultant", "property_manager")


def test_a_denial_needs_a_lawful_ground_discussion_and_counsel(world):
    with Session(world["plain"]) as s:
        rid = fh.record_request(s.connection(), world["prop"], kind="modification",
                                asked="A ramp at the back door.", channel="phone",
                                requester_name="Prospect")  # fmt: skip
        with pytest.raises(fh.FairHousingRefused, match="lawful grounds"):
            fh.decide(s.connection(), rid, world["prop"], status="denied", decision="x" * 50)
        with pytest.raises(DBAPIError):
            s.execute(text("UPDATE fairhousing.request SET status = 'denied', decision = 'No', "
                           "denial_ground = 'undue_burden', decided_at = now(), decided_by = "
                           "'x' WHERE id = :r"), {"r": rid})  # fmt: skip
        s.rollback()


# Animals --------------------------------------------------------------------------------------


def test_an_assistance_animal_carries_no_pet_fee_and_stands_on_its_request(world):
    with Session(world["plain"]) as s:
        conn = s.connection()
        home = fh.households(conn, world["prop"])[0]
        fh.add_animal(conn, world["prop"], home["id"], name="Biscuit", species="Dog",
                      kind="pet", monthly_fee="25", deposit="200")  # fmt: skip
        with pytest.raises(fh.FairHousingRefused, match="granted request"):
            fh.add_animal(conn, world["prop"], home["id"], name="Juniper", species="Dog",
                          kind="assistance")  # fmt: skip
        rid = fh.record_request(conn, world["prop"], kind="animal", channel="email",
                                agreement_id=home["id"], asked="My dog helps me.")  # fmt: skip
        fh.decide(conn, rid, world["prop"], status="granted", decision="Welcome, Juniper.")
        with pytest.raises(fh.FairHousingRefused, match="no pet rent"):
            fh.add_animal(conn, world["prop"], home["id"], name="Juniper", species="Dog",
                          kind="assistance", request_id=rid, deposit="200")  # fmt: skip
        fh.add_animal(conn, world["prop"], home["id"], name="Juniper", species="Dog",
                      kind="assistance", request_id=rid)  # fmt: skip
        with pytest.raises(DBAPIError), s.begin_nested():
            s.execute(text("UPDATE fairhousing.animal SET deposit = 100 WHERE name = "
                           "'Juniper'"))  # fmt: skip
        s.rollback()


# Wording on the screens ---------------------------------------------------------------------


def test_a_broadcast_that_excludes_is_held_and_logged(world):
    c = client(world)
    page = c.get("/team/broadcasts").text
    before = q(world, "SELECT count(*) FROM comms.broadcast")[0][0]
    r = c.post(
        "/team/broadcasts",
        data={"csrf": csrf(page), "to": "all", "channel": "sms", "purpose": "community",
              "body": "Reminder: the pool is adults only after 6."},
        follow_redirects=False,
    )  # fmt: skip
    assert r.status_code == 303 and "message_fair_housing" in r.headers["location"]
    assert q(world, "SELECT count(*) FROM comms.broadcast")[0][0] == before
    held = q(world, "SELECT surface, outcome FROM fairhousing.wording_check "
             "WHERE excerpt LIKE '%adults only%'")  # fmt: skip
    assert [(h.surface, h.outcome) for h in held] == [("broadcast", "held")]
    assert "Wording Held and Flagged" in c.get("/team/fair-housing").text


def test_an_age_based_amenity_rule_is_held_with_the_reason(world):
    c = client(world)
    page = c.get("/team/amenities").text
    r = c.post(
        "/team/amenities",
        data={"csrf": csrf(page), "name": "Splash Pad", "code": "SPLASH", "kind": "pool",
              "access": "open", "rules": "Children under 12 must be with an adult."},
    )  # fmt: skip
    assert r.status_code == 422
    assert "Held for fair housing" in r.text and "Write the rule for every user" in r.text
    assert q(world, "SELECT outcome FROM fairhousing.wording_check WHERE surface = 'amenity'")


def test_the_digest_and_a_poll_are_read_before_they_are_kept(world):
    c = client(world)
    page = c.get("/team/digest").text
    day = re.search(r'action="/team/digest/([0-9-]+)/entries"', page).group(1)
    r = c.post(f"/team/digest/{day}/entries",
               data={"csrf": csrf(page), "category": "announcement",
                     "body": "The new pickleball court is perfect for retirees."})  # fmt: skip
    assert r.status_code == 422 and "Held for fair housing" in r.text
    polls = c.get("/team/polls").text
    r = c.post(
        "/team/polls/new",
        data={
            "csrf": csrf(polls),
            "question": "Should the clubhouse be adults only on Fridays?",
            "ask": "yes_no",
            "for": "resident",
        },
    )
    assert r.status_code == 422 and "Held for fair housing" in r.text


def test_age_wording_is_lawful_only_at_a_verified_community(world):
    prop = world["prop"]
    with Session(world["plain"]) as s:
        conn = s.connection()
        with pytest.raises(fh.WordingHeld, match="80%"):
            fh.guard(conn, prop, "broadcast", "Our 55 and over community welcomes you.")
        s.execute(text("UPDATE inventory.property_profile SET age_qualified = true "
                       "WHERE entity_id = :p"), {"p": prop})  # fmt: skip
        fh.save_policy(
            conn,
            prop,
            older_persons_policy_on="2026-01-01",
            poster_displayed_on="2026-01-01",
            note="Rules and regulations",
        )
        homes = fh.households(conn, prop)
        for h in homes:
            fh.record_age(conn, prop, h["id"], verified_on=date.today().isoformat(),
                          method="signed_certification", occupant_55_plus=True)  # fmt: skip
        status = fh.age_status(conn, prop, date.today())
        assert status["qualified"] and status["share"] == 100
        assert fh.guard(conn, prop, "broadcast", "Our 55 and over community welcomes you.") == []
        stale = fh.age_status(conn, prop, date.today() + timedelta(days=800))
        assert not stale["qualified"] and any("two years" in g for g in stale["gaps"])
        s.rollback()


# Criteria, training, public pages ------------------------------------------------------------


def test_screening_criteria_are_uniform_and_lawful(world):
    with Session(world["plain"]) as s:
        conn, prop, today = s.connection(), world["prop"], date.today()
        form = {"effective_on": today.isoformat(), "income_multiple": "2.5",
                "income_rule": "Every lawful source counts.", "credit_rule": "No open "
                "collections from a landlord.", "rental_history_rule": "Two years of "
                "history, or a guarantor.", "criminal_rule": "Arrests of any kind.",
                "occupancy_per_bedroom": "2"}  # fmt: skip
        with pytest.raises(fh.FairHousingRefused, match="convictions only"):
            fh.publish_criteria(conn, prop, form, today)
        form["criminal_rule"] = "Convictions only, assessed individually."
        with pytest.raises(fh.FairHousingRefused, match="two people per bedroom"):
            fh.publish_criteria(conn, prop, {**form, "occupancy_per_bedroom": "1"}, today)
        with pytest.raises(fh.WordingHeld):
            fh.publish_criteria(conn, prop, {**form, "income_rule": "No Section 8."}, today)
        fh.publish_criteria(conn, prop, form, today)
        assert fh.current_criteria(conn, prop, today)["income_multiple"] == 2.5
        with pytest.raises(DBAPIError), s.begin_nested():
            s.execute(text("UPDATE fairhousing.screening_criteria SET credit_rule = 'x'"))
        s.rollback()


def test_training_is_tracked_for_every_team_member(world):
    c = client(world)
    page = c.get("/team/fair-housing").text
    assert "Annual Training" in page and ">Due<" in page
    member = re.search(r'name="member" required><option value="([^"]+)"', page).group(1)
    r = c.post("/team/fair-housing/training",
               data={"csrf": csrf(page), "member": member,
                     "completed_on": date.today().isoformat(), "provider": "Counsel"},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert q(world, "SELECT count(*) FROM fairhousing.training")[0][0] == 1


def test_public_policy_page_and_the_mark(world):
    anon = TestClient(world["app"], base_url="https://testserver")
    page = anon.get("/fair-housing")
    assert page.status_code == 200 and "source of income" in page.text
    assert "Equal Housing Opportunity" in page.text
    assert "Equal Housing Opportunity" in anon.get("/sign-in").text
    assert "Equal Housing Opportunity" in client(world, world["logins"][2]).get("/").text


# Sealed person facts (Ara's ruling 2026-12-09) -------------------------------------------------


def test_sealed_facts_seal_open_log_and_no_one_else_reads_them(world):
    from sqlalchemy.exc import DBAPIError

    from upp.fairhousing.sealed import SealedRefused, open_fact, seal_fact

    eng, party = world["ledger"], world["people"][0]
    seal_fact(eng, party, "date_of_birth", "1950-04-02", "Rent Manager import 2026-12-08")
    seal_fact(eng, party, "date_of_birth", "1950-04-03", "corrected at the resident's request")
    with eng.begin() as c:
        c.execute(text("SET LOCAL ROLE upp_vault"))
        raw = c.execute(text("SELECT sealed_value FROM vault.person_fact LIMIT 1")).scalar()
    assert bytes(raw).startswith(b"UPE1") and b"1950" not in bytes(raw)
    with pytest.raises(SealedRefused):
        open_fact(eng, party, "date_of_birth", "screening")
    with pytest.raises(SealedRefused):
        seal_fact(eng, party, "race", "x", "import")
    assert open_fact(eng, party, "date_of_birth", "resident_request") == "1950-04-03"
    assert open_fact(eng, party, "primary_language", "counsel_review") is None
    rows = q(world, "SELECT action FROM vault.person_fact_event ORDER BY at")
    assert [r.action for r in rows] == ["sealed", "sealed", "opened"]
    for role in ("upp_app", "upp_ledger_writer"):
        with pytest.raises(DBAPIError, match="permission denied"), eng.begin() as c:
            c.execute(text(f"SET LOCAL ROLE {role}"))
            c.execute(text("SELECT sealed_value FROM vault.person_fact LIMIT 1"))
    with pytest.raises(DBAPIError, match="append-only|permission denied"), eng.begin() as c:
        c.execute(text("SET LOCAL ROLE upp_vault"))
        c.execute(text("DELETE FROM vault.person_fact"))


def test_no_decision_path_imports_the_sealed_facts():
    import pathlib

    src = pathlib.Path(__file__).resolve().parents[1] / "src" / "upp"
    users = [
        str(f.relative_to(src))
        for f in src.rglob("*.py")
        if "fairhousing.sealed" in f.read_text() or "import sealed" in f.read_text()
    ]
    assert users == [], f"sealed person facts read outside the vault module: {users}"


# Protected class registry (decision 0056) ------------------------------------------------------


def test_registry_shows_federal_and_state_and_names_the_local_gaps(world):
    c = client(world)
    page = c.get("/team/fair-housing").text
    assert "Protected Class Registry" in page
    for cls in (
        "Familial status",
        "Disability",
        "Source of income",
        "Gender identity or expression",
    ):
        assert cls in page
    assert "county is not recorded" in page and "city, village or township is not recorded" in page
    token = csrf(page)
    bad = c.post("/team/fair-housing/places",
                 data={"csrf": token, "county": "Kent County", "municipal": ""})  # fmt: skip
    assert bad.status_code == 422 and "US-MI/" in bad.text
    ok = c.post("/team/fair-housing/places",
                data={"csrf": token, "county": "US-MI/Demo County",
                      "municipal": "US-MI/City of Demo"},
                follow_redirects=False)  # fmt: skip
    assert ok.status_code == 303
    page = c.get("/team/fair-housing").text
    assert "City of Demo has not been searched for local ordinances yet." in page
    with Session(world["plain"]) as s:
        s.execute(
            text(
                "INSERT INTO fairhousing.protected_class (place, level, protected_class, "
                "source_citation, verified_on, confidence, effective) VALUES "
                "('US-MI/City of Demo', 'municipal', 'Student status', 'Demo Code 9-1', "
                "'2026-12-09', 'inferred', '[2026-01-01,)')"
            )
        )
        s.commit()
    page = c.get("/team/fair-housing").text
    assert "Student status" in page and "City of Demo has not been searched" not in page
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="recorded once"):
        s.execute(text("UPDATE fairhousing.protected_class SET protected_class = 'x' "
                       "WHERE place = 'US-MI/City of Demo'"))  # fmt: skip
    with Session(world["plain"]) as s, pytest.raises(DBAPIError, match="never deleted"):
        s.execute(text("DELETE FROM fairhousing.protected_class WHERE place = 'US'"))
    with Session(world["plain"]) as s:  # counsel's review may be recorded
        s.execute(text("UPDATE fairhousing.protected_class SET counsel_review = 'reviewed' "
                       "WHERE place = 'US-MI/City of Demo'"))  # fmt: skip
        s.commit()


def test_local_findings_for_the_portfolio_are_loaded(world):
    c = client(world)
    token = csrf(c.get("/team/fair-housing").text)
    ok = c.post("/team/fair-housing/places",
                data={"csrf": token, "county": "US-MI/Calhoun County",
                      "municipal": "US-MI/City of Albion"}, follow_redirects=False)  # fmt: skip
    assert ok.status_code == 303
    page = c.get("/team/fair-housing").text
    for cls in ("Education", "Height", "Weight"):
        assert cls in page
    assert "Calhoun County: no local ordinance found (searched December 9, 2026)." in page
    assert "Albion Township" in page  # the boundary caution
    ok = c.post("/team/fair-housing/places",
                data={"csrf": token, "county": "US-MI/Lapeer County",
                      "municipal": "US-MI/Almont Township"}, follow_redirects=False)  # fmt: skip
    page = c.get("/team/fair-housing").text
    assert "Almont Township: no local ordinance found" in page and "Weight" not in page
