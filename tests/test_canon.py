"""The canon library and the Experience Delivery page (decision 0065).

Every document here is synthetic: Word files built in the test with the canon's paragraph
styles and file names, carrying test words, never the canon's text."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime
from xml.sax.saxutils import escape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import BY_KEY, guard_for
from upp.access.roles import ROLES
from upp.access.store import assign_role
from upp.canon import docx, experience, store
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build
from upp.web.team_experience import canon_title

DB = "upp_test_canon"
TEAM = "jordan@kingsbrook.example"

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
NUMBERING = (
    f'<w:numbering {NS}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
    '<w:numFmt w:val="decimal"/></w:lvl></w:abstractNum><w:abstractNum w:abstractNumId="1">'
    '<w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>'
)


def para(style: str | None, words: str, num: int | None = None) -> str:
    ppr = ""
    if style or num:
        inner = f'<w:pStyle w:val="{style}"/>' if style else ""
        if num:
            inner += f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num}"/></w:numPr>'
        ppr = f"<w:pPr>{inner}</w:pPr>"
    runs = "".join(f"<w:r><w:t xml:space=\"preserve\">{escape(w)}</w:t></w:r>"
                   for w in re.split(r"(?<= )", words))  # fmt: skip
    return f"<w:p>{ppr}{runs}</w:p>"


def table(*rows: tuple[str, ...]) -> str:
    trs = "".join(
        "<w:tr>" + "".join(f"<w:tc>{para(None, c)}</w:tc>" for c in row) + "</w:tr>" for row in rows
    )
    return f"<w:tbl>{trs}</w:tbl>"


def make_docx(body: list[str]) -> bytes:
    xml = f"<w:document {NS}><w:body>{''.join(body)}</w:body></w:document>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
        z.writestr("word/numbering.xml", NUMBERING)
    return buf.getvalue()


def title_block(code: str, title: str) -> list[str]:
    return [
        para("TitleSuperscript", f"TEST DOCUMENT {code}"),
        para("Title", title),
        para("Subtitle", f"Tagline of {code}"),
        para("TitleBlockText", f"Purpose line of {code}."),
        para(None, "Confidential · August 29, 2026"),
    ]


def playbook(*, version: int = 157, leave_out: str | None = None, extra: str = "") -> bytes:
    """A synthetic D02 with the headings the Experience Delivery page reads."""
    body = title_block("D02", "THE TEST PLAYBOOK")
    body += [para("Heading1Superscript", "SECTION 01"), para("Heading1", "Opening"),
             para(None, "Opening words of the test playbook.")]  # fmt: skip
    body += [para("Heading1Superscript", "SECTION 02"), para("Heading1", "The Credo")]
    body += [para("Heading2", "Credo Card — Panel 2: Inside Left"),
             para("Heading3", "Our Purpose"), para(None, "Test purpose words."),
             para("Heading3", "Our Promise"), para(None, "Test promise words.")]  # fmt: skip
    body += [para("Heading2", "Credo Card — Panel 3: Inside Right: The Seven Standards")]
    practice = []
    for s in experience.STANDARDS:
        if s.name != leave_out:
            body += [para("Heading3", s.name), para(None, f"Test words for S{s.number}.")]
        practice.append(f"{s.name} — S{s.number} is test practice number {s.number}.")
    body += [para("Heading2", "Credo Card — Panel 4: Back: Daily Affirmation"),
             para(None, "Test affirmation words.")]  # fmt: skip
    body += [para("Heading2", "The Standards in Practice"),
             para(None, "Lead-in words. " + " ".join(practice))]  # fmt: skip
    body += [
        para("Heading2", "A Test List"),
        para("ListParagraph", "First step.", 1),
        para("ListParagraph", "Second step.", 1),
        para("ListParagraph", "A bullet.", 2),
    ]
    body += [table(("Term", "Meaning"), ("Recovery Sequence", "The test definition"))]
    body += [para("Heading1Superscript", "SECTION 06"), para("Heading1", "Service"),
             para(None, f"Test service clocks words. {extra}".strip())]  # fmt: skip
    body += [para("Heading1Superscript", "SECTION 21"), para("Heading1", "Measurement")]
    for s in experience.SIGNATURES:
        body += [para("Heading3", s.name), para(None, f"Test signature words {s.number}.")]
    body += [para(None, f"D02_UncommonPursuitPlaybook_2026-08-29_v{version}")]
    return make_docx(body)


def conviction() -> bytes:
    sentences = " ".join(
        f"{loc.sentence} test feeling words." for a in experience.AUDIENCES for loc in a.feelings
    )
    return make_docx(
        title_block("D01", "OUR TEST CONVICTION")
        + [
            para(None, f"Opening test sentence. {sentences} Closing test sentence."),
            para(None, "D01_OurConviction_2026-08-22_v19"),
        ]  # fmt: skip
    )


D02_NAME = "D02_UncommonPursuitPlaybook_2026-08-29_v157.docx"
D01_NAME = "D01_OurConviction_2026-08-22_v19.docx"


# The reader ---------------------------------------------------------------------------------


def test_reader_keeps_every_paragraph_word_for_word_in_place():
    d = docx.read(playbook(), D02_NAME)
    assert (d.doc_key, d.code, d.version, str(d.dated)) == (
        "D02_UncommonPursuitPlaybook", "D02", 157, "2026-08-29")  # fmt: skip
    assert (d.label, d.title, d.tagline) == (
        "TEST DOCUMENT D02",
        "THE TEST PLAYBOOK",
        "Tagline of D02",
    )
    assert d.passages[0].style == "meta" and d.passages[-1].style == "meta"
    s1 = next(p for p in d.passages if p.body == "Test words for S1.")
    assert s1.section == "02" and s1.section_title == "The Credo"
    assert s1.path == (
        "Credo Card — Panel 3: Inside Right: The Seven Standards",
        "The Person Comes First",
    )
    lists = [p for p in d.passages if p.style == "list"]
    assert [(p.body, p.list_format) for p in lists] == [
        ("First step.", "decimal"),
        ("Second step.", "decimal"),
        ("A bullet.", "bullet"),
    ]
    rows = [p.body for p in d.passages if p.style == "table"]
    assert rows == ["Term | Meaning", "Recovery Sequence | The test definition"]
    assert [p.ordinal for p in d.passages] == list(range(1, len(d.passages) + 1))


@pytest.mark.parametrize(
    "name",
    [
        "PROPOSED_GuestExperience_2026-12-04_v05.docx",
        "D02_UncommonPursuitPlaybook_2026-08-29.docx",
        "D02_UncommonPursuitPlaybook_2026-08-29_v157.pdf",
        "D02_UncommonPursuitPlaybook_2026-13-40_v157.docx",
    ],
)
def test_only_canon_file_names_are_taken(name):
    with pytest.raises(docx.NotCanon):
        docx.read(playbook(), name)


def test_a_section_number_with_a_letter_is_kept():
    data = make_docx(title_block("D04", "T") + [para("Heading1Superscript", "SECTION 5A"),
                     para("Heading1", "Digest"), para(None, "Words.")])  # fmt: skip
    d = docx.read(data, "D04_ResidentExperience_2026-08-28_v92.docx")
    assert {p.section for p in d.passages if p.style != "meta"} == {"05A"}


def test_titles_show_in_title_case_with_their_words_unchanged():
    assert canon_title("THE MEASUREMENT & ACCOUNTABILITY FRAMEWORK") == (
        "The Measurement & Accountability Framework")  # fmt: skip
    assert canon_title("THE RECOVERY OF A HOME") == "The Recovery of a Home"


def test_every_trace_names_a_catalog_feature_and_a_concept():
    assert experience.check() == []


# The library --------------------------------------------------------------------------------


def test_loading_is_append_only_and_versioned(session):
    conn = session.connection()
    first = store.load(conn, playbook(), D02_NAME)
    assert first.status == "loaded", first.message
    assert store.load(conn, playbook(), D02_NAME).status == "already"
    changed = store.load(conn, playbook(extra="Changed."), D02_NAME)
    assert changed.status == "refused" and "new version number" in changed.message
    older = store.load(conn, playbook(version=150), D02_NAME.replace("v157", "v150"))
    assert older.status == "refused" and "older" in older.message
    newer = store.load(
        conn, playbook(version=158, extra="Newer."), D02_NAME.replace("v157", "v158")
    )
    assert newer.status == "loaded"
    assert [d["version"] for d in store.current(conn)] == [158]
    assert [v["version"] for v in store.versions(conn, "D02_UncommonPursuitPlaybook")] == [158, 157]
    assert store.document(conn, "D02_UncommonPursuitPlaybook", 157)["version"] == 157
    with pytest.raises(DBAPIError, match="append-only"), conn.begin_nested():
        conn.execute(text("UPDATE canon.passage SET body = 'Paraphrase.'"))
    with pytest.raises(DBAPIError, match="append-only"), conn.begin_nested():
        conn.execute(text("DELETE FROM canon.document"))


def test_block_opening_search_and_cite(session):
    conn = session.connection()
    store.load(conn, playbook(), D02_NAME)
    store.load(conn, conviction(), D01_NAME)
    got = store.block(conn, "D02_UncommonPursuitPlaybook", "02", "This Place Runs Like a Clock")
    assert [c.body for c in got] == ["Test words for S3."]
    assert got[0].where == "D02 v157 §02" and got[0].href.endswith("#p" + str(got[0].ordinal))
    assert store.block(conn, "D02_UncommonPursuitPlaybook", "02", "No Such Heading") == []
    assert [c.body for c in store.block(conn, "D02_UncommonPursuitPlaybook", "06", None)] == [
        "Test service clocks words."]  # fmt: skip
    opening = store.opening(conn, "D01_OurConviction")
    assert len(opening) == 1 and opening[0].body.startswith("Opening test sentence.")
    hits = store.search(conn, "service clocks")
    assert hits and hits[0].section == "06" and "[[" in hits[0].excerpt
    assert store.search(conn, "Confidential") == []  # furniture is never doctrine
    assert (
        store.cite(conn, "D02_UncommonPursuitPlaybook", got[0].ordinal).body == "Test words for S3."
    )


# The screens --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        jordan = s.execute(
            text("SELECT party_id FROM identity.user_account WHERE login = :l"), {"l": TEAM}
        ).scalar_one()
        resident = s.execute(
            text(
                "SELECT ua.login FROM identity.user_account ua JOIN identity.party_role r "
                "ON r.party_id = ua.party_id AND r.role = 'resident' LIMIT 1"
            )
        ).scalar_one()
    yield {"app": create_app(plain, ledger), "plain": plain, "prop": result["property"],
           "jordan": jordan, "resident": resident}  # fmt: skip
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_every_team_role_reads_the_page_and_only_the_principal_loads():
    team = [r for r in ROLES if r.door == "team"]
    assert all(r.rights().get("experience.delivery") == "V" for r in team if r.key != "principal")
    assert {r.key for r in team if "A" in r.rights().get("admin.canon", "")} == {"principal"}
    assert guard_for("/team/experience", "GET") == ("experience.delivery", "V")
    assert guard_for("/team/experience/canon/load", "POST") == ("admin.canon", "AE")
    assert BY_KEY["experience.delivery"].route == "/team/experience"


def test_the_page_before_and_after_the_canon_is_loaded(world):
    c = client(world)
    before = c.get("/team/experience")
    assert before.status_code == 200 and "The Canon Is Not Loaded Yet" in before.text
    assert 'href="/team/experience"' in before.text  # first in the rail
    library = c.get("/team/experience/canon").text
    assert "Load Canon Documents" not in library  # a General Manager reads; does not load
    refused = c.post(
        "/team/experience/canon/load",
        data={"csrf": csrf(library)},
        files=[("files", (D02_NAME, playbook(leave_out="Make It Home")))],
    )
    assert refused.status_code == 403

    with Session(world["plain"]) as s, s.begin():
        assign_role(
            s, world["jordan"], "principal", world["prop"], datetime(2026, 1, 1, tzinfo=UTC)
        )
    library = c.get("/team/experience/canon").text
    assert "Load Canon Documents" in library
    files = [
        ("files", (D02_NAME, playbook(leave_out="Make It Home"))),
        ("files", (D01_NAME, conviction())),
        ("files", ("PROPOSED_GuestExperience_2026-12-04_v05.docx", playbook())),
    ]
    loaded = c.post("/team/experience/canon/load", data={"csrf": csrf(library)}, files=files)
    assert loaded.status_code == 200
    assert loaded.text.count('ok">Loaded<') == 2 and ">Refused<" in loaded.text

    page = c.get("/team/experience").text
    assert "Test purpose words." in page and "Test promise words." in page
    assert (
        "Test words for S1." in page
        and "The Person Comes First — S1 is test practice number 1." in page
    )
    assert "Test signature words 5." in page and "Test affirmation words." in page
    # A heading the loaded version lacks is shown as missing, never re-worded.
    assert "Make It Home (D02 §02) is not in the loaded version" in page
    assert "Make It Home — S6 is test practice number 6." in page
    # The features that deliver each concept, with the passage that makes the link.
    assert "Service Requests" in page and "Daily Lineup" in page and "D02 v157 §02" in page
    # Audiences: Our Conviction's sentence for each, and plain gaps where no document governs.
    assert "The investor is a partner test feeling words." in page
    assert "No canon document at the Artifacts root governs the hotel guest" in page
    assert "Opening test sentence." in page

    hits = c.get("/team/experience/canon", params={"q": "service clocks"}).text
    assert "<mark>" in hits and "D02 v157 §06" in hits
    reader = c.get("/team/experience/canon/D02_UncommonPursuitPlaybook").text
    assert "The Test Playbook" in reader and "Test words for S2." in reader
    assert "<ol><li" in reader and "Recovery Sequence | The test definition" in reader
    assert c.get("/team/experience/canon/D09_TrainingCurriculum").status_code == 404


def test_a_resident_reads_nothing_of_the_canon(world):
    c = client(world, world["resident"])
    assert c.get("/team/experience", follow_redirects=False).status_code == 303
    with world["plain"].connect() as cx, cx.begin():
        # The application role with no team member's session behind it sees no passage.
        cx.execute(text("SET LOCAL ROLE upp_app"))
        assert cx.execute(text("SELECT count(*) FROM canon.passage")).scalar() == 0
