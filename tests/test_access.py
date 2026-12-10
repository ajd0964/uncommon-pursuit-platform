"""Roles and permissions (decision 0040): Enable, View, Add, Edit and Delete on every
feature; dashboards assembled from a role's rights. Synthetic people only."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import BY_KEY, DOORS, FEATURES
from upp.access.roles import BY_ROLE, ROLES, SCOPES
from upp.access.store import assign_role, rights_of
from upp.access.widgets import BY_WIDGET, WIDGETS, assemble
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.core import COOKIE, transaction
from upp.web.demo import PASSWORD, build

DB = "upp_test_access"
TEAM = "jordan@kingsbrook.example"

# Ara 2026-12-08: owner, district manager, property manager, asset manager, resident,
# guest, maintenance tech, maintenance supervisor, accountant, controller, bookkeeper; and
# "owner" is both the principal and an outside owner of record (card, 2026-12-08).
NAMED = (
    "principal",
    "owner_of_record",
    "district_manager",
    "property_manager",
    "asset_manager",
    "resident",
    "guest",
    "maintenance_tech",
    "maintenance_supervisor",
    "accountant",
    "controller",
    "bookkeeper",
)


# The catalog, roles and widgets, without a database ----------------------------------------


def test_every_feature_is_well_formed_and_traces_to_the_register():
    keys = [f.key for f in FEATURES]
    assert len(keys) == len(set(keys))
    routes = [f.route for f in FEATURES if f.route]
    assert len(routes) == len(set(routes))
    for f in FEATURES:
        assert re.fullmatch(r"[a-z]+\.[a-z_]+", f.key), f.key
        assert f.door in DOORS and f.status in ("live", "partial", "planned")
        assert f.functions and all(re.fullmatch(r"F\d\d\.\d\d", x) for x in f.functions)
        assert f.actions.startswith("V") and re.fullmatch("V?A?E?D?", f.actions)
        # Delete is explained wherever it exists: nothing is erased.
        assert bool(f.delete_means) == ("D" in f.actions), f.key
        assert f.name == f.name.title() or f.name[0].isupper()


def test_every_named_role_exists_with_a_scope_on_its_door():
    for key in NAMED:
        assert key in BY_ROLE
    for r in ROLES:
        assert r.scope in SCOPES
        assert r.door == "team" or r.scope == "own"
        for fkey in r.rights():
            assert BY_KEY[fkey].door == r.door


def test_principal_holds_every_right_on_every_team_feature():
    rights = BY_ROLE["principal"].rights()
    for f in FEATURES:
        if f.door == "team":
            assert rights[f.key] == f.actions


def test_rights_never_exceed_what_a_feature_offers():
    for r in ROLES:
        for fkey, rights in r.rights().items():
            assert set(rights) <= set(BY_KEY[fkey].actions)


def test_every_widget_needs_a_real_right_and_fits_a_scope():
    keys = [w.key for w in WIDGETS]
    assert len(keys) == len(set(keys))
    for w in WIDGETS:
        f = BY_KEY[w.feature]
        assert w.right in f.actions, w.key
        assert w.scopes and set(w.scopes) <= set(SCOPES)
        assert 1 <= w.span <= 12 and w.kind in ("kpi", "card")
        if w.action:
            assert w.action[1] in BY_KEY[w.action[0]].actions
        # Every widget traces through its feature to register functions.
        assert w.functions


def test_every_role_assembles_a_dashboard_and_each_door_has_its_frame():
    for r in ROLES:
        d = assemble(r.rights(), r.scope, r.focus)
        assert d.cards, r.key
        assert len(d.strip) <= 8 and len(d.cards) <= 9
    tech = BY_ROLE["maintenance_tech"]
    assert assemble(tech.rights(), tech.scope, tech.focus).cards[0].key == "c.my_day"
    ctrl = BY_ROLE["controller"]
    first = assemble(ctrl.rights(), ctrl.scope, ctrl.focus).cards[0]
    assert BY_KEY[first.feature].module in ("Accounting", "Payments")
    # Guest, investor and owner of record get their frames; the gaps are named by status.
    for key in ("guest", "investor", "owner_of_record"):
        r = BY_ROLE[key]
        cards = assemble(r.rights(), r.scope, r.focus).cards
        assert cards and any(w.status != "live" for w in cards)


def test_a_new_role_assembles_itself_from_its_grants():
    rights = {"service.requests": "VAE", "service.field": "VAE"}
    d = assemble(rights, "own")
    assert [w.key for w in d.cards] == ["c.my_day"]
    assert ("c.my_day", "Report Something") in d.actions
    # Without Add on Service Requests the card's action does not appear.
    d2 = assemble({"service.requests": "VE", "service.field": "VAE"}, "own")
    assert d2.actions == []


def test_pinned_widgets_come_first():
    r = BY_ROLE["property_manager"]
    d = assemble(r.rights(), r.scope, r.focus, pinned=("c.reviews",))
    assert d.cards[0] is BY_WIDGET["c.reviews"]


# In the database --------------------------------------------------------------------------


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
        "logins": [login for login, _ in result["logins"]],
    }
    plain.dispose()
    ledger.dispose()


def token_for(world, login=TEAM) -> str:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c.cookies[COOKIE]


def test_the_catalog_and_roles_are_seeded(world):
    with world["plain"].connect() as c:
        assert c.execute(text("SELECT count(*) FROM access.feature")).scalar() == len(FEATURES)
        assert c.execute(text("SELECT count(*) FROM access.role")).scalar() == len(ROLES)
        for r in ROLES:
            got = {
                row.feature_key: "".join(
                    x
                    for x, on in zip(
                        "VAED",
                        (row.can_view, row.can_add, row.can_edit, row.can_delete),
                        strict=True,
                    )
                    if on
                )
                for row in c.execute(
                    text(
                        "SELECT g.* FROM access.grant g JOIN access.role r ON r.id = g.role_id "
                        "WHERE r.key = :k"
                    ),
                    {"k": r.key},
                )
            }
            assert got == r.rights(), r.key


def test_a_grant_carries_only_what_its_feature_offers_on_its_own_door(world):
    with world["plain"].connect() as c:
        pm = c.execute(text("SELECT id FROM access.role WHERE key = 'property_manager'")).scalar()
    for sql, msg in (
        # General Ledger is View only.
        (
            "UPDATE access.grant SET can_add = true WHERE role_id = :r AND feature_key = 'acct.gl'",
            "offers only V",
        ),
        # Add without View.
        (
            "UPDATE access.grant SET can_view = false WHERE role_id = :r "
            "AND feature_key = 'service.requests'",
            "grant_check",
        ),
        # A resident feature on a team role.
        (
            "INSERT INTO access.grant (role_id, feature_key, can_view) "
            "VALUES (:r, 'resident.pay', true)",
            "is a resident feature",
        ),
        ("DELETE FROM access.grant WHERE role_id = :r", "Clear its rights"),
        ("DELETE FROM access.role WHERE id = :r", "Retire the role"),
    ):
        with pytest.raises(DBAPIError, match=msg), world["plain"].begin() as c:
            c.execute(text(sql), {"r": pm})


def test_rights_follow_roles_in_force_enabled_grants_and_unretired_roles(world):
    eng = world["plain"]
    token = token_for(world)
    with transaction(eng, "upp_app", token) as s:
        held = rights_of(s)
        assert held.rights == BY_ROLE["property_manager"].rights()
        assert held.scope == "property"
        assert held.can("service.requests", "D") and not held.can("acct.gl", "A")
        assert not held.can("admin.roles")
    # Switching Enable off hides the feature and keeps its rights.
    with eng.begin() as c:
        c.execute(
            text(
                "UPDATE access.grant g SET enabled = false FROM access.role r "
                "WHERE r.id = g.role_id AND r.key = 'property_manager' "
                "AND g.feature_key = 'portfolio.reviews'"
            )
        )
    with transaction(eng, "upp_app", token) as s:
        assert "portfolio.reviews" not in rights_of(s).rights
    with eng.connect() as c:
        kept = c.execute(
            text(
                "SELECT can_view AND can_add AND can_edit FROM access.grant g "
                "JOIN access.role r ON r.id = g.role_id "
                "WHERE r.key = 'property_manager' AND g.feature_key = 'portfolio.reviews'"
            )
        ).scalar()
        assert kept
    # A second role adds its rights to the first.
    with eng.begin() as c:
        jordan = c.execute(
            text(
                "SELECT party_id FROM access.assignment a JOIN access.role r ON r.id = a.role_id "
                "WHERE r.key = 'property_manager'"
            )
        ).scalar()
    from sqlalchemy.orm import Session

    with Session(eng) as s:
        assign_role(s, jordan, "bookkeeper", world["prop"], datetime(2026, 1, 1, tzinfo=UTC))
        s.commit()
    with transaction(eng, "upp_app", token) as s:
        held = rights_of(s)
        assert held.can("acct.journal", "A") and held.can("service.requests", "D")
        assert {r["key"] for r in held.roles} == {"property_manager", "bookkeeper"}
    # Retiring a role, or ending an assignment, takes its rights away.
    with eng.begin() as c:
        c.execute(
            text(
                "UPDATE access.role SET retired_at = now(), retired_reason = 'test' "
                "WHERE key = 'bookkeeper'"
            )
        )
        c.execute(
            text(
                "UPDATE access.assignment a SET valid = tstzrange(lower(valid), now()) "
                "FROM access.role r WHERE r.id = a.role_id AND r.key = 'property_manager'"
            )
        )
    with transaction(eng, "upp_app", token) as s:
        assert rights_of(s).rights == {}


def test_only_roles_and_permissions_may_change_roles(world):
    eng = world["plain"]
    resident = world["logins"][0]
    token = token_for(world, resident)
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        transaction(eng, "upp_app", token) as s,
    ):
        s.execute(
            text(
                "INSERT INTO access.role (key, name, door, scope) "
                "VALUES ('night_auditor', 'Night Auditor', 'team', 'property')"
            )
        )
    with transaction(eng, "upp_app", token_for(world, resident)) as s:
        # A resident reads role definitions (not personal data) and only their own
        # assignment.
        assert s.execute(text("SELECT count(*) FROM access.role")).scalar() == len(ROLES)
        assert s.execute(text("SELECT count(*) FROM access.assignment")).scalar() == 1
        assert rights_of(s).rights == BY_ROLE["resident"].rights()
    # Give a team member the administrator role; now they can define a role.
    with eng.begin() as c:
        avery = c.execute(
            text("SELECT party_id FROM identity.party_role WHERE role = 'team_member' LIMIT 1")
        ).scalar()
    from sqlalchemy.orm import Session

    with Session(eng) as s:
        assign_role(s, avery, "administrator", world["prop"], datetime(2026, 1, 1, tzinfo=UTC))
        s.commit()
    login = {
        p: login
        for p, login in eng.connect().execute(
            text(
                "SELECT ua.party_id, ua.login FROM identity.user_account ua WHERE ua.party_id = :p"
            ),
            {"p": avery},
        )
    }[avery]
    with transaction(eng, "upp_app", token_for(world, login)) as s:
        rid = s.execute(
            text(
                "INSERT INTO access.role (key, name, door, scope, focus) VALUES "
                "('night_auditor', 'Night Auditor', 'team', 'property', '{Accounting}') "
                "RETURNING id"
            )
        ).scalar()
        s.execute(
            text(
                "INSERT INTO access.grant (role_id, feature_key, can_view, can_add) VALUES "
                "(:r, 'acct.journal', true, true), (:r, 'acct.trial_balance', true, false)"
            ),
            {"r": rid},
        )
    with eng.connect() as c:
        n = c.execute(
            text(
                "SELECT count(*) FROM governance.audit_event WHERE table_name IN "
                "('access.role', 'access.grant') AND actor_party = :p"
            ),
            {"p": avery},
        ).scalar()
        assert n == 3


def test_every_destructive_action_needs_delete():
    """Decision 0074: deletion is a permissions feature. Every action that undoes a record
    needs Delete; ordinary posts need Add or Edit."""
    from upp.access.catalog import guard_for

    for path, feature in (
        ("/team/payables/invoices/x/void", "acct.payables"),
        ("/team/payables/requests/x/cancel", "acct.vendor_payments"),
        ("/team/payables/vendors/x/contacts/y/end", "acct.vendor_portal"),
        ("/team/amenities/bookings/x/cancel", "service.amenities"),
        ("/team/amenities/bookings/x/end", "service.amenities"),
        ("/team/surveys/x/discard", "insight.surveys"),
        ("/team/close/x/reopen", "acct.close"),
        ("/team/vendors/x/retire", "service.vendors"),
        ("/team/admin/api/x/revoke", "admin.api"),
    ):
        assert guard_for(path, "POST") == (feature, "D"), path
    assert guard_for("/team/payables/invoices/x/approve", "POST") == ("acct.payables", "AE")
    assert guard_for("/team/payables/invoices/x/void", "GET") == ("acct.payables", "V")
