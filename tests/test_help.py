"""Process Help (decision 0078): every process chart is drawn from the code it describes,
fits, and opens only to people whose roles show its feature."""

from __future__ import annotations

import importlib
import re
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import BY_KEY as FEATURES
from upp.access.roles import ROLES
from upp.help import chart
from upp.help.flows import ALL, BY_KEY, print_charts
from upp.help.units import SECTIONS, UNITS
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_webhelp"
TEAM = "jordan@kingsbrook.example"


def test_keys_are_unique_and_every_flow_names_a_feature():
    assert len(BY_KEY) == len(ALL)
    assert [f.key for f in ALL if f.feature not in FEATURES] == []
    assert [(f.key, r) for f in ALL for r in f.related if r not in BY_KEY] == []


def test_print_charts_fit_the_page_at_true_size():
    """The manual sets each chart top to bottom at the 6.5 inch measure (624 px at 96 to
    the inch) and within the page's height, so 9 pt type prints at 9 pt; a wider or taller
    chart prints in clean parts."""
    for f in ALL:
        parts = print_charts(f)
        if len(parts) > 1:
            assert {s.num for p in parts for s in p.steps if s.num} == {
                s.num for s in f.steps if s.num
            }, f.key
        for p in parts:
            lay = chart.lay_out(p, down=True)
            assert lay.width <= 624, p.key
            assert lay.height <= 850, p.key
            assert chart.problems(lay) == [], p.key


def test_every_flow_is_a_whole_procedure_unit():
    """Purpose, trigger, owner, done, escalation and record for every process, and one
    sentence for every step and decision, no more and no fewer (OFS manual, Type V)."""
    assert set(UNITS) == set(BY_KEY)
    gaps = []
    for f in ALL:
        u = UNITS[f.key]
        assert u.section in SECTIONS, f.key
        for name in ("purpose", "trigger", "owner", "done", "escalate", "record"):
            if not getattr(u, name).strip():
                gaps.append((f.key, name))
        ids = {s.id for s in f.steps if s.kind in ("step", "decision")}
        if set(u.steps) != ids:
            gaps.append((f.key, sorted(ids ^ set(u.steps))))
    assert gaps == []


_LATIN = re.compile(r"\b(e\.g|i\.e|etc|viz|cf)\.", re.I)
_CONTRACTION = re.compile(r"\b\w+n't\b|\b\w+'(ll|re|ve|d|m)\b", re.I)


def _sentences(text_):
    return [x for x in re.split(r"(?<=[.!?])\s+", text_.strip()) if x]


def test_procedure_words_are_field_language():
    """OFS Section 28: no semicolon, contraction or Latin abbreviation; an instruction runs
    and a description run to 20 words at most (counted plainly, which over-counts)."""
    bad = []
    for key, u in UNITS.items():
        texts = [u.purpose, u.trigger, u.owner, u.done, u.escalate, u.record, *u.steps.values()]
        for t in texts:
            if ";" in t or _LATIN.search(t) or _CONTRACTION.search(t):
                bad.append((key, t))
            for sent in _sentences(t):
                limit = 20
                if len(sent.split()) > limit or not sent.endswith("."):
                    bad.append((key, sent))
    assert bad == []


def test_every_step_names_a_function_that_exists():
    missing = []
    for f in ALL:
        for s in f.steps:
            if not s.code:
                continue
            module, name = s.code.split(":")
            mod = importlib.import_module(f"upp.{module}")
            if not callable(getattr(mod, name, None)):
                missing.append((f.key, s.id, s.code))
    assert missing == []


def test_every_flow_is_connected():
    """Arrows join steps that exist; every box but a start is reached, every box but an end
    leads on, and every decision branches in at least two labelled ways."""
    for f in ALL:
        ids = {s.id for s in f.steps}
        assert {a.source for a in f.arrows} <= ids, f.key
        assert {a.target for a in f.arrows} <= ids, f.key
        assert {s.lane for s in f.steps} <= set(f.lanes), f.key
        for s in f.steps:
            ins = [a for a in f.arrows if a.target == s.id]
            outs = [a for a in f.arrows if a.source == s.id]
            if s.kind != "start" and s is not f.steps[0]:
                assert ins, (f.key, s.id, "never reached")
            if s.kind != "end":
                assert outs, (f.key, s.id, "leads nowhere")
            if s.kind == "decision":
                assert len(outs) >= 2 and all(a.label for a in outs), (f.key, s.id)


def test_every_chart_draws_clean():
    """No arrow crosses a box it does not join, no label sits on a box, every word fits."""
    found = {f.key: chart.problems(chart.lay_out(f)) for f in ALL}
    assert {k: v for k, v in found.items() if v} == {}


@pytest.mark.parametrize("look", ["app", "ofs"])
def test_svg_is_well_formed(look):
    for f in ALL:
        root = ET.fromstring(chart.svg(f, look))
        assert root.tag.endswith("svg"), f.key


def test_console_charts_carry_no_inline_style():
    """The console's content security policy forbids inline styles: the app look styles by
    class only."""
    for f in ALL:
        assert "style=" not in chart.svg(f, "app"), f.key


def test_ofs_charts_use_the_ofs_diagram_values():
    s = chart.svg(BY_KEY["invoice-to-payment"], "ofs")
    assert 'stroke="#1B3A5C"' in s  # Dark Blue boxes
    assert 'stroke="#6B6E74"' in s  # Medium Gray connectors
    assert "Palatino Linotype" in s


def test_the_seven_payables_stages_are_numbered_as_the_owner_set_them():
    f = BY_KEY["invoice-to-payment"]
    nums = {s.id: s.num for s in f.steps}
    order = (
        "receive",
        "approve_gm",
        "approve_p",
        "enter",
        "request",
        "approve_pay",
        "issue",
        "paid",
    )
    assert [nums[k] for k in order] == ["1", "2", "2", "3", "4", "5", "6", "7"]


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain}
    plain.dispose()
    ledger.dispose()


def signed_in(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def _role_of(world, login: str) -> str:
    with world["plain"].connect() as c:
        return c.execute(
            text(
                "SELECT r.key FROM access.assignment a JOIN access.role r ON r.id = a.role_id "
                "JOIN identity.user_account x ON x.party_id = a.party_id WHERE x.login = :l LIMIT 1"
            ),
            {"l": login},
        ).scalar()


def test_index_and_a_chart_open_for_the_controller(world):
    c = signed_in(world, CONTROLLER)
    home = c.get("/team/help")
    assert home.status_code == 200 and "Process Help" in home.text
    assert "Month-End Close" in home.text
    page = c.get("/team/help/month-end-close")
    assert page.status_code == 200
    assert 'class="flowchart"' in page.text and "Step By Step" in page.text
    assert "Certify the close" in page.text
    assert c.get("/team/help/no-such-process").status_code == 404


def test_charts_follow_the_role(world):
    """A chart whose feature the role does not show is neither listed nor opened."""
    role = _role_of(world, TEAM)
    rights = next(r for r in ROLES if r.key == role).rights()
    hidden = [f for f in ALL if f.feature not in rights]
    shown = [f for f in ALL if f.feature in rights]
    assert hidden and shown
    c = signed_in(world)
    home = c.get("/team/help").text
    assert f'/team/help/{shown[0].key}"' in home
    assert f'/team/help/{hidden[0].key}"' not in home
    assert c.get(f"/team/help/{hidden[0].key}").status_code == 403


def test_a_screen_links_to_its_process(world):
    c = signed_in(world, CONTROLLER)
    page = c.get("/team/close").text
    assert "How This Works" in page
    assert re.search(r'href="/team/help/month-end-close"', page)
