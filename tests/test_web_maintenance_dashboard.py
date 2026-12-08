"""Maintenance on the dashboard (decisions 0042 to 0044): preventive work due, equipment near
the end of its life, parts to reorder and purchase orders, each drawn from the record for
the roles whose rights reach them. Synthetic communities only."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from tests.conftest import TEMPLATE, _recreate
from upp.access.widgets import BY_WIDGET, allowed
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_maint_dash"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    built = build(plain, ledger)
    # Jordan moves to maintenance supervisor, whose dashboard leads with Service And Maintenance.
    from datetime import UTC, datetime

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from upp.access.store import assign_role

    with Session(plain) as s:
        jordan = s.execute(
            text(
                "SELECT id FROM identity.party WHERE given_name = 'Jordan' AND family_name = "
                "'Reyes'"
            )
        ).scalar_one()
        s.execute(
            text(
                "UPDATE access.assignment a SET valid = tstzrange(lower(a.valid), now()) "
                "FROM access.role r WHERE r.id = a.role_id AND r.key = 'property_manager' "
                "AND a.party_id = :j"
            ),
            {"j": jordan},
        )
        assign_role(
            s, jordan, "maintenance_supervisor", built["property"], datetime(2026, 1, 1, tzinfo=UTC)
        )
        s.commit()
    yield {"app": create_app(plain, ledger)}
    plain.dispose()
    ledger.dispose()


def test_the_technicians_rights_reach_the_maintenance_widgets():
    from upp.access.roles import ROLES

    tech = next(r for r in ROLES if r.key == "maintenance_tech")
    keys = {w.key for w in allowed(tech.rights(), "own")}
    assert {"c.preventive", "c.parts", "k.pm_overdue"} <= keys
    assert "c.orders" not in keys  # orders are a property-scope card
    assert BY_WIDGET["c.orders"].feature == "service.purchasing"


def test_the_supervisors_dashboard_draws_maintenance_from_the_record(world):
    c = TestClient(world["app"], base_url="https://testserver")
    c.post("/sign-in", data={"login": "jordan@kingsbrook.example", "password": PASSWORD})
    page = c.get("/team/dashboard?all=1").text
    assert "Preventive Overdue" in page
    assert "Emergency Generator Test" in page  # the overdue generator test, live
    assert "Toilet flapper" in page or "Dryer vent hose" in page  # parts to reorder
    assert "PO-KBX-0002" in page  # the order waiting for the General Manager
