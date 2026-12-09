"""Languages (decision 0060): the person's own choice, reviewed translations, formats in the
reader's language, the resident door in Spanish, and the fair housing guardrail that keeps
a person's language out of everything but what they read."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from babel.messages.pofile import read_po
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate, db_raises
from upp.ledger import ledger_engine
from upp.locale import catalog, formats
from upp.locale.preference import negotiate
from upp.locale.seed import PO, approve_for_demo, load_drafts
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

SRC = Path(__file__).resolve().parent.parent / "src" / "upp"
DB = "upp_test_locale"
TEAM = "jordan@kingsbrook.example"


# The catalog in the database ---------------------------------------------------------------


def _draft(session, msgid="Pay", msgstr="Pagar", actor="drafter"):
    session.execute(text("SELECT set_config('upp.actor', :a, true)"), {"a": actor})
    return session.execute(
        text(
            "INSERT INTO locale.message (language, msgid, msgstr, source) "
            "VALUES ('es', :m, :s, 'machine') RETURNING id"
        ),
        {"m": msgid, "s": msgstr},
    ).scalar_one()


def _approve(session, mid, actor):
    session.execute(text("SELECT set_config('upp.actor', :a, true)"), {"a": actor})
    session.execute(text("UPDATE locale.message SET status = 'approved' WHERE id = :i"), {"i": mid})


def test_english_and_spanish_are_offered_and_the_rest_wait(session):
    offered = (
        session.execute(text("SELECT tag FROM locale.language WHERE offered ORDER BY tag"))
        .scalars()
        .all()
    )
    assert offered == ["en", "es"]
    rtl = session.execute(text("SELECT direction FROM locale.language WHERE tag = 'ar'")).scalar()
    assert rtl == "rtl"


def test_a_draft_is_approved_only_by_someone_other_than_its_drafter(session):
    mid = _draft(session)
    with db_raises(session, DBAPIError, "other than its drafter"):
        _approve(session, mid, "drafter")
    _approve(session, mid, "reviewer")
    row = session.execute(
        text("SELECT status, approved_by FROM locale.message WHERE id = :i"), {"i": mid}
    ).one()
    assert tuple(row) == ("approved", "reviewer")


def test_the_glossary_refuses_tenant_and_unit_in_spanish(session):
    mid = _draft(session, "Your home", "Su unidad")
    with db_raises(session, DBAPIError, "unidad"):
        _approve(session, mid, "reviewer")
    mid = _draft(session, "Resident", "Inquilino")
    with db_raises(session, DBAPIError, "inquilino"):
        _approve(session, mid, "reviewer")
    # A word that only contains a prohibited one is not caught by it.
    mid = _draft(session, "Community", "Comunidad")
    _approve(session, mid, "reviewer")


def test_a_translation_carries_no_markup_and_its_words_never_change(session):
    with db_raises(session, DBAPIError, "msgstr"):
        _draft(session, "Pay", "<script>x</script>")
    mid = _draft(session)
    with db_raises(session, DBAPIError, "fixed"):
        session.execute(
            text("UPDATE locale.message SET msgstr = 'Abonar' WHERE id = :i"), {"i": mid}
        )
    with db_raises(session, DBAPIError, "never deleted"):
        session.execute(text("DELETE FROM locale.message WHERE id = :i"), {"i": mid})


def test_a_choice_must_be_an_offered_language(session):
    pid = session.execute(
        text("INSERT INTO identity.party (kind, given_name) VALUES ('person', 'Ana') RETURNING id")
    ).scalar_one()
    with db_raises(session, DBAPIError, "not offered"):
        session.execute(
            text(
                "INSERT INTO locale.preference (party_id, language, set_by) "
                "VALUES (:p, 'ar', 'self')"
            ),
            {"p": pid},
        )
    session.execute(
        text(
            "INSERT INTO locale.preference (party_id, language, set_by) VALUES (:p, 'es', 'self')"
        ),
        {"p": pid},
    )
    with db_raises(session, DBAPIError, "append-only"):
        session.execute(text("UPDATE locale.preference SET language = 'en'"))


# Formats ---------------------------------------------------------------------------------


def test_english_formats_are_unchanged_and_spanish_takes_its_own():
    assert formats.money(Decimal("-1234.5"), lang="en") == "-$1,234.50"
    assert formats.day(date(2026, 12, 9), lang="en") == "December 9, 2026"
    assert formats.day(date(2026, 12, 9), "short", lang="en") == "Dec 9"
    assert formats.day(date(2026, 12, 9), lang="es") == "9 de diciembre de 2026"
    assert formats.time_of_day(datetime(2026, 1, 1, 16, 30), lang="en") == "4:30 PM"
    assert "p.m." in formats.time_of_day(datetime(2026, 1, 1, 16, 30), lang="es")
    assert formats.money(1234, "JPY", lang="es") == "¥1,234"
    assert formats.round_minor(Decimal("10.005"), "USD") == Decimal("10.01")
    assert formats.round_minor(Decimal("10.5"), "JPY") == Decimal("11")
    assert formats.round_minor(Decimal("1.2345"), "KWD") == Decimal("1.235")
    assert formats.direction("ar") == "rtl" and formats.direction("es") == "ltr"


def test_the_browser_language_is_honoured_only_among_offered_languages():
    assert negotiate("es-MX,es;q=0.9,en;q=0.8", ["en", "es"]) == "es"
    assert negotiate("fr-FR,fr;q=0.9", ["en", "es"]) == "en"
    assert negotiate("en-US,es;q=0.5", ["en", "es"]) == "en"
    assert negotiate(None, ["en", "es"]) == "en"


# Coverage and the guardrail ----------------------------------------------------------------


def test_the_spanish_drafts_cover_every_string_of_the_resident_door():
    with open(PO / "es.po", "rb") as fh:
        po = {m.id for m in read_po(fh) if m.id}
    missing = sorted(catalog.door_strings("resident") - po)
    assert not missing, f"resident door strings without a Spanish draft: {missing}"


def test_the_spanish_drafts_use_no_word_the_glossary_refuses():
    banned = [
        "inquilino",
        "inquilina",
        "inquilinos",
        "arrendatario",
        "queja",
        "quejas",
        "unidad",
        "morosidad",
        "administración",
    ]
    with open(PO / "es.po", "rb") as fh:
        for m in read_po(fh):
            for word in banned:
                assert not re.search(rf"(^|[^\w]){word}($|[^\w])", m.string or "", re.I), (
                    m.id,
                    word,
                )


# Modules that may read a person's chosen language: the language layer itself, the doors
# (to draw the page in it) and messaging (to send in it). Nothing else: not screening,
# pricing, leasing, marketing audiences or any score (fair housing, decision 0060).
ALLOWED = {
    "locale/preference.py",
    "locale/catalog.py",
    "locale/formats.py",
    "locale/seed.py",
    "web/core.py",
    "web/app.py",
    "web/resident.py",
    "web/team_locale.py",
}


def test_no_module_but_the_doors_and_messaging_reads_a_persons_language():
    offenders = []
    pattern = re.compile(
        r"locale\.preference|from upp\.locale import preference|"
        r"from upp\.locale\.preference import|language_choice"
    )
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel in ALLOWED or rel.startswith("comms/"):
            continue
        if pattern.search(path.read_text()):
            offenders.append(rel)
    assert not offenders, f"these modules read a person's language: {offenders}"


def test_the_language_layer_never_opens_the_sealed_vault():
    for path in (SRC / "locale").rglob("*.py"):
        body = path.read_text()
        assert "upp.fairhousing.sealed" not in body and "open_fact" not in body, path
        assert "vault." not in body, path


# The resident door in Spanish --------------------------------------------------------------


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, "ledger": ledger, **demo}
    plain.dispose()
    ledger.dispose()


def client(world, login=None, **headers) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver", headers=headers)
    if login:
        r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
        assert r.status_code == 200, r.text
    return c


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def test_machine_drafts_reach_no_one_until_reviewed(world):
    with world["plain"].begin() as c:
        added = load_drafts(c, "es")
    assert added > 100
    catalog.refresh(force=True)
    login, _home = world["logins"][0]
    c = client(world, login)
    page = c.get("/account")
    form = csrf(page.text)
    r = c.post("/account/language", data={"csrf": form, "language": "es"})
    assert r.status_code == 200
    # Spanish chosen, nothing approved: the English shows, never a draft.
    assert "How We Reach You" in r.text
    assert "Cómo nos comunicamos" not in r.text
    assert '<html lang="es" dir="ltr">' in r.text


def test_once_approved_the_resident_door_speaks_spanish(world):
    with world["plain"].begin() as c:
        approved = approve_for_demo(c, "es")
    assert approved > 100
    catalog.refresh(force=True)
    login, _home = world["logins"][0]
    c = client(world, login)
    home = c.get("/")
    assert "Inicio" in home.text and "Pagar" in home.text
    assert re.search(r"Buen(os|as) (días|tardes|noches)", home.text)
    account = c.get("/account")
    assert "Cómo nos comunicamos con usted" in account.text
    assert "Igualdad de oportunidades en la vivienda" in account.text
    # Back to English is one tap, and the choice is the resident's own, on the record.
    c.post("/account/language", data={"csrf": csrf(account.text), "language": "en"})
    assert "How We Reach You" in c.get("/account").text
    with world["plain"].connect() as conn:
        kinds = conn.execute(text("SELECT DISTINCT set_by FROM locale.preference")).scalars().all()
    assert kinds == ["self"]


def test_before_sign_in_the_browser_or_the_device_choice_decides(world):
    c = client(world, **{"accept-language": "es-MX,es;q=0.9"})
    page = c.get("/sign-in")
    assert "Iniciar sesión" in page.text
    c2 = client(world)
    assert "Sign In" in c2.get("/sign-in").text
    r = c2.post("/language", data={"language": "es", "back": "/sign-in"})
    assert "Iniciar sesión" in r.text
    # A language not offered changes nothing.
    c3 = client(world)
    c3.post("/language", data={"language": "ar", "back": "//evil.example"})
    assert "Sign In" in c3.get("/sign-in").text


def test_the_team_reviews_and_exports_translations(world):
    c = client(world, TEAM)
    page = c.get("/team/translations?language=es")
    assert page.status_code == 200
    assert "Translations" in page.text and "Spanish" in page.text
    po = c.get("/team/translations/es.po")
    assert po.status_code == 200
    assert b'msgid "Pay"' in po.content and b'msgstr "Pagar"' in po.content
