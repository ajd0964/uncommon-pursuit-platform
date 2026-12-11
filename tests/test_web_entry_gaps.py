# ruff: noqa: F811  (the shared `world` fixture is imported, then requested by name)
"""Entering a new item of every record type (decision 0082). The walkthrough found four
records nobody could enter from the console: a team member, a resident's portal sign-in, a
property's bank account and a community's mailbox. Each now has its screen, and the lease a
new apartment or suite is sent is named for what it leases. Synthetic Kingsbrook only."""

from __future__ import annotations

import base64
import re

from tests.test_web import client, csrf, q, world  # noqa: F401  (world is a fixture)
from upp.identity import invite as invitations
from upp.identity import secrets
from upp.web.demo import CONTROLLER, PRINCIPAL


def post(c, page_url: str, url: str, data: dict):
    token = csrf(c.get(page_url).text)
    return c.post(url, data={"csrf": token, **data}, follow_redirects=False)


def accept(c, token: str, password: str) -> None:
    """Choose a password from the link and set up the authenticator."""
    assert "Choose A Password" in c.get(f"/welcome/{token}").text
    step = c.post(f"/welcome/{token}", data={"password": password, "password_again": password})
    if "One More Step" in step.text:
        key = re.search(r'name="key" value="([^"]+)"', step.text).group(1).replace(" ", "")
        auth = re.search(r'name="auth_id" value="([^"]+)"', step.text).group(1)
        secret = base64.b32decode(key + "=" * (-len(key) % 8))
        done = c.post(
            f"/welcome/{token}/code",
            data={"auth_id": auth, "code": secrets.totp(secret, secrets.totp_step())},
        )
        assert "done=welcome" in str(done.url)
    assert "This Link Has Ended" in c.get(f"/welcome/{token}").text


def test_a_team_member_is_added_invited_given_access_and_ended(world, monkeypatch):
    monkeypatch.setattr(invitations, "token_urlsafe", lambda n: "team-walk-token-0001")
    team = client(world, PRINCIPAL)
    prop = world["property"]
    page = team.get("/team/admin/people")
    assert page.status_code == 200 and "Add Team Member" in page.text
    r = post(
        team,
        "/team/admin/people",
        "/team/admin/people",
        {
            "given_name": "Casey",
            "family_name": "Walker",
            "email": "casey.walker@kingsbrook.example",
            "role": "property_manager",
            "places": str(prop),
        },
    )
    assert r.status_code == 303 and "member_added" in r.headers["location"], r.text
    party = q(
        world,
        "SELECT party_id FROM identity.user_account WHERE login = :l",
        l="casey.walker@kingsbrook.example",
    )
    assert q(
        world,
        "SELECT count(*) FROM identity.party_role WHERE party_id = :p AND role = 'team_member' "
        "AND entity_id = :e",
        p=party,
        e=prop,
    )
    assert (
        q(
            world,
            "SELECT r.key FROM access.assignment x JOIN access.role r ON r.id = x.role_id "
            "WHERE x.party_id = :p",
            p=party,
        )
        == "property_manager"
    )
    # The record of the email keeps the words without the link.
    body = q(
        world,
        "SELECT body FROM comms.message WHERE party_id = :p AND purpose = 'account'",
        p=party,
    )
    assert "/welcome/…" in body and "team-walk-token-0001" not in body
    assert "Invited" in team.get("/team/admin/people").text
    # The link opens the team console's welcome; the sign-in then asks for the code.
    newcomer = client(world)
    accept(newcomer, "team-walk-token-0001", "a long walkthrough passphrase")
    first = newcomer.post(
        "/sign-in",
        data={
            "login": "casey.walker@kingsbrook.example",
            "password": "a long walkthrough passphrase",
        },
    )
    assert "One More Step" in first.text or first.url.path.startswith("/team")
    assert "Signs In" in team.get("/team/admin/people").text

    # Another role, then ended on the day.
    r = post(
        team,
        "/team/admin/people",
        f"/team/admin/people/{party}/access",
        {"role": "leasing_consultant", "places": str(prop)},
    )
    assert "access_given" in r.headers["location"]
    asg = q(
        world,
        "SELECT x.id FROM access.assignment x JOIN access.role r ON r.id = x.role_id "
        "WHERE x.party_id = :p AND r.key = 'leasing_consultant'",
        p=party,
    )
    r = post(team, "/team/admin/people", f"/team/admin/people/assignments/{asg}/end", {})
    assert "access_ended" in r.headers["location"]
    assert q(world, "SELECT upper(valid) IS NOT NULL FROM access.assignment WHERE id = :a", a=asg)
    # The team role at the property stays while another assignment there is in force.
    assert q(
        world,
        "SELECT count(*) FROM identity.party_role WHERE party_id = :p AND role = 'team_member' "
        "AND valid @> now()",
        p=party,
    )


def test_a_member_without_team_members_and_access_cannot_add_one(world):
    controller = client(world, CONTROLLER)
    assert controller.get("/team/admin/people").status_code in (403, 404)


def test_a_household_member_is_invited_to_the_resident_portal(world, monkeypatch):
    monkeypatch.setattr(invitations, "token_urlsafe", lambda n: "resident-walk-token-1")
    team = client(world, PRINCIPAL)
    # A household whose lessee has no sign-in yet.
    row = None
    with world["plain"].connect() as c:
        from sqlalchemy import text

        row = c.execute(
            text(
                "SELECT ap.agreement_id, ap.party_id FROM agreement.agreement_party ap "
                "JOIN agreement.agreement a ON a.id = ap.agreement_id "
                "WHERE ap.role = 'lessee' AND a.status IN ('draft', 'pending_signature') "
                "AND NOT EXISTS (SELECT 1 "
                "FROM identity.user_account u WHERE u.party_id = ap.party_id) LIMIT 1"
            )
        ).one()
    people = f"/team/residents/{row.agreement_id}/people"
    page = team.get(people).text
    # Give them an email first if none is on file.
    if "Add an email to invite them" in page:
        given = re.search(
            rf'action="/team/residents/{row.agreement_id}/people/{row.party_id}".*?name="given" '
            r'value="([^"]*)"',
            page,
            re.S,
        ).group(1)
        family = re.search(
            rf'action="/team/residents/{row.agreement_id}/people/{row.party_id}".*?name="family" '
            r'value="([^"]*)"',
            page,
            re.S,
        ).group(1)
        r = post(
            team,
            people,
            f"{people}/{row.party_id}",
            {"given": given, "family": family, "email": "walk.resident@kingsbrook.example"},
        )
        assert r.status_code == 303, r.text
    assert "Invite To The Resident Portal" in team.get(people).text
    r = post(team, people, f"{people}/{row.party_id}/invite", {})
    assert r.status_code == 303 and "portal_invited" in r.headers["location"], r.text
    assert "Invited; link good to" in team.get(people).text
    resident = client(world)
    page = resident.get("/welcome/resident-walk-token-1").text
    assert "Your resident portal" in page
    accept(resident, "resident-walk-token-1", "my own home passphrase")
    # Once used, the household's page shows the sign-in and offers no second invitation.
    assert "Signs In To The Portal" in team.get(people).text
    r = post(team, people, f"{people}/{row.party_id}/invite", {})
    assert r.status_code == 422 and "already signs in" in r.text


def test_a_bank_account_is_added_with_its_own_cash_account(world):
    team = client(world, PRINCIPAL)
    prop = world["property"]
    assert "Add Bank Account" in team.get("/team/ledger/banks").text
    r = post(
        team,
        "/team/ledger/banks",
        "/team/ledger/banks",
        {
            "entity_id": str(prop),
            "purpose": "security_deposits",
            "name": "Deposit Trust",
            "institution": "Demonstration Bank",
            "account_last4": "4321",
            "opened_on": "2026-12-01",
        },
    )
    assert r.status_code == 303 and "bank_added" in r.headers["location"], r.text
    trust = q(
        world,
        "SELECT is_trust FROM ledger.bank_account WHERE entity_id = :e AND account_last4 = '4321'",
        e=prop,
    )
    assert trust is True
    # Each bank account has a cash account of its own.
    assert q(
        world,
        "SELECT count(DISTINCT ledger_account_id) = count(*) FROM ledger.bank_account "
        "WHERE entity_id = :e",
        e=prop,
    )
    bad = post(
        team,
        "/team/ledger/banks",
        "/team/ledger/banks",
        {
            "entity_id": str(prop),
            "purpose": "operating",
            "name": "Operating 2",
            "institution": "Demonstration Bank",
            "account_last4": "12",
            "opened_on": "2026-12-01",
        },
    )
    assert bad.status_code == 422 and "last four digits" in bad.text


def test_a_lease_is_named_for_what_it_leases():
    from upp.agreement.signing import LEASE_TITLES, SPACE_WORDS

    assert LEASE_TITLES["lot_lease"] == "Home Site Lease"
    assert LEASE_TITLES["commercial_lease"] == "Commercial Lease"
    assert SPACE_WORDS["retail_suite"] == "retail suite"
