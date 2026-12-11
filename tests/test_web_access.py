"""Roles And Permissions on screen (decision 0040): the rail and the routes follow a role's
rights; the role editor sets Enable, View, Add, Edit and Delete; the dashboard assembles
from them. Synthetic people only."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.access.store import assign_role
from upp.access.widgets import BY_WIDGET
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build
from upp.web.team_dashboard import _tile

DB = "upp_test_web_access"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        jordan = s.execute(
            text("SELECT ua.party_id FROM identity.user_account ua WHERE ua.login = :l"),
            {"l": TEAM},
        ).scalar_one()
    yield {
        "app": create_app(plain, ledger),
        "plain": plain,
        "prop": result["property"],
        "jordan": jordan,
    }
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_property_manager_sees_their_rail_and_not_administration(world):
    c = client(world)
    today = c.get("/team").text
    assert 'href="/team/requests"' in today and 'href="/team/ledger"' in today
    assert "/team/admin/roles" not in today
    assert c.get("/team/admin/roles").status_code == 403


def test_switching_a_feature_off_hides_it_and_refuses_its_route(world):
    c = client(world)
    assert c.get("/team/vendors").status_code == 200
    with world["plain"].begin() as cx:
        cx.execute(
            text(
                "UPDATE access.grant g SET enabled = false FROM access.role r "
                "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                "AND g.feature_key = 'service.vendors'"
            )
        )
    try:
        assert 'href="/team/vendors"' not in c.get("/team").text
        assert c.get("/team/vendors").status_code == 403
    finally:
        with world["plain"].begin() as cx:
            cx.execute(
                text(
                    "UPDATE access.grant g SET enabled = true FROM access.role r "
                    "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                    "AND g.feature_key = 'service.vendors'"
                )
            )


def test_view_only_refuses_posts(world):
    # General Ledger is View; posting rent needs Rent Run Add, which a bookkeeper-only
    # copy without Add would lack.
    c = client(world)
    page = c.get("/team/billing").text
    with world["plain"].begin() as cx:
        cx.execute(
            text(
                "UPDATE access.grant g SET can_add = false FROM access.role r "
                "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                "AND g.feature_key = 'acct.billing'"
            )
        )
    try:
        r = c.post("/team/billing/run", data={"csrf": csrf(page)})
        assert r.status_code == 403
    finally:
        with world["plain"].begin() as cx:
            cx.execute(
                text(
                    "UPDATE access.grant g SET can_add = true FROM access.role r "
                    "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                    "AND g.feature_key = 'acct.billing'"
                )
            )


def test_the_dashboard_assembles_from_the_role(world):
    c = client(world)
    page = c.get("/team/dashboard")
    assert page.status_code == 200
    html = page.text
    assert "My Dashboard" in html and "Property Manager" in html
    assert "Service Queue" in html and "Open Balance Aging" in html
    # Every contact carries Call, Text and Email; a missing channel is shown switched off.
    aging = html.split('id="w-c-aging"')[1].split("</section>")[0]
    assert "Call</" in aging and "Text</" in aging and "Email</" in aging
    # A built feature is a live card: Prospects (decision 0076) is no longer a frame.
    prospects = html.split('id="w-c-prospects"')[1].split("</section>")[0]
    assert "Not built yet." not in prospects
    # A planned feature is a frame naming what it waits on, never a figure. The property
    # manager's cards are all built now, so the rule is checked on a planned widget directly.
    framed = _tile(BY_WIDGET["c.applications"], None, {})
    assert framed["state"] == "frame" and framed["functions"] == "F04.02"
    # A card's action shows only when its screen exists.
    assert "Enter Bill" not in html
    assert "Roles And Permissions" not in html.split("<main")[1]


def test_a_role_change_reshapes_the_dashboard(world):
    c = client(world)
    assert "Open Balance Aging" in c.get("/team/dashboard").text
    with world["plain"].begin() as cx:
        cx.execute(
            text(
                "UPDATE access.grant g SET can_edit = false FROM access.role r "
                "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                "AND g.feature_key = 'residents.collections'"
            )
        )
    try:
        assert "Open Balance Aging" not in c.get("/team/dashboard").text
    finally:
        with world["plain"].begin() as cx:
            cx.execute(
                text(
                    "UPDATE access.grant g SET can_edit = true FROM access.role r "
                    "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                    "AND g.feature_key = 'residents.collections'"
                )
            )


def test_an_administrator_defines_a_role_and_its_rights_take_effect(world):
    with Session(world["plain"]) as s:
        assign_role(
            s, world["jordan"], "administrator", world["prop"], datetime(2026, 1, 1, tzinfo=UTC)
        )
        s.commit()
    c = client(world)
    matrix = c.get("/team/admin/roles")
    assert matrix.status_code == 200
    assert "Roles And Permissions" in matrix.text and "Maintenance Technician" in matrix.text
    token = csrf(matrix.text)
    r = c.post(
        "/team/admin/roles",
        data={
            "csrf": token,
            "name": "Night Auditor",
            "door": "team",
            "scope": "property",
            "copy": "bookkeeper",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith(
        "/team/admin/roles/night_auditor"
    )
    editor = c.get("/team/admin/roles/night_auditor").text
    assert "Dashboard Preview" in editor and "Bills To Enter And Approve" in editor
    # Save: Journal Entries Add and Edit; Rent Run off but kept; Delete on a View-only
    # feature is ignored; Accounting leads the dashboard.
    form = {
        "csrf": csrf(editor),
        "name": "Night Auditor",
        "scope": "property",
        "focus:Accounting": "on",
        "on:acct.journal": "on",
        "V:acct.journal": "on",
        "A:acct.journal": "on",
        "E:acct.journal": "on",
        "V:acct.billing": "on",
        "A:acct.billing": "on",
        "on:acct.gl": "on",
        "D:acct.gl": "on",
    }
    assert (
        c.post("/team/admin/roles/night_auditor", data=form, follow_redirects=False).status_code
        == 303
    )
    with world["plain"].connect() as cx:
        rows = {
            g.feature_key: (g.enabled, g.can_view, g.can_add, g.can_edit, g.can_delete)
            for g in cx.execute(
                text(
                    "SELECT g.* FROM access.grant g JOIN access.role r ON r.id = g.role_id "
                    "WHERE r.key = 'night_auditor'"
                )
            )
        }
        assert rows["acct.journal"] == (True, True, True, True, False)
        assert rows["acct.billing"] == (False, True, True, False, False)
        assert rows["acct.gl"] == (True, False, False, False, False)  # no Delete on a report
        assert rows["acct.payables"][0] is False  # copied, then left unchecked
        focus = cx.execute(
            text("SELECT focus FROM access.role WHERE key = 'night_auditor'")
        ).scalar()
        assert focus == ["Accounting"]
    # Retire it, with a reason.
    page = c.get("/team/admin/roles/night_auditor").text
    assert (
        c.post(
            "/team/admin/roles/night_auditor/retire",
            data={"csrf": csrf(page), "why": "Merged into Bookkeeper"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    with world["plain"].connect() as cx:
        assert (
            cx.execute(
                text("SELECT retired_reason FROM access.role WHERE key = 'night_auditor'")
            ).scalar()
            == "Merged into Bookkeeper"
        )


def test_a_filed_document_opens_only_with_view_on_the_feature_that_owns_it(world):
    """Decision 0073: a signed lease opens for a role with Leases, not for one without, and
    the household and community stop linking to it for that role."""
    c = client(world)
    with world["plain"].connect() as cx:
        doc, agreement = cx.execute(
            text(
                "SELECT tv.document_id, tv.agreement_id FROM agreement.term_version tv "
                "WHERE tv.document_id IS NOT NULL LIMIT 1"
            )
        ).one()
    assert c.get(f"/team/documents/{doc}").status_code == 200
    with world["plain"].begin() as cx:
        cx.execute(
            text(
                "UPDATE access.grant g SET enabled = false FROM access.role r "
                "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                "AND g.feature_key = 'leasing.leases'"
            )
        )
    try:
        assert c.get(f"/team/documents/{doc}").status_code == 403
        assert f"/team/documents/{doc}" not in c.get(f"/team/residents/{agreement}").text
        assert f"/team/documents/{doc}" not in c.get("/team/community").text
    finally:
        with world["plain"].begin() as cx:
            cx.execute(
                text(
                    "UPDATE access.grant g SET enabled = true FROM access.role r "
                    "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                    "AND g.feature_key = 'leasing.leases'"
                )
            )
