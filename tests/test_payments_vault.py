"""Stage 2 of running our own card processing (decision 0034): the card vault, onboarding
each community as a sponsored merchant, and risk rules. Synthetic data; published test
card numbers only; no money moves."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.access.store import assign_role
from upp.ledger import ledger_engine
from upp.payments.service import CardsUnavailable, charge_card
from upp.payments.vault import (
    CardRefused,
    brand_of,
    check_card,
    luhn_ok,
    open_card,
    remove,
    tokenize,
)
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_vault"
TEAM = "jordan@kingsbrook.example"
DAY = date(2026, 12, 8)
VISA = "4242424242424242"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    with plain.connect() as c:
        prop = c.execute(
            text("SELECT property_id FROM payments.merchant WHERE accepts_cards LIMIT 1")
        ).scalar()
    # Merchant onboarding and risk rules belong to the controller (decision 0038).
    with Session(plain) as s:
        jordan = s.execute(
            text("SELECT party_id FROM identity.user_account WHERE login = :l"), {"l": TEAM}
        ).scalar_one()
        assign_role(s, jordan, "controller", prop, datetime(2026, 1, 1, tzinfo=UTC))
        s.commit()
    app = create_app(plain, ledger)
    yield {"plain": plain, "ledger": ledger, "prop": prop, "app": app, **demo}
    plain.dispose()
    ledger.dispose()


def q(world, sql, **params):
    with world["ledger"].connect() as c:
        return c.execute(text(sql), params).scalar()


_used: set = set()


def household(world):
    with world["ledger"].connect() as c:
        rows = c.execute(
            text(
                "SELECT a.id, ap.party_id FROM agreement.agreement a JOIN "
                "agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
                "WHERE a.status IN ('active', 'draft') AND a.property_id = :p ORDER BY a.id"
            ),
            {"p": world["prop"]},
        ).all()
    for a, party in rows:
        if a not in _used:
            _used.add(a)
            return a, party
    raise AssertionError("no household left")


def vaulted(world, party, pan=VISA, save=False):
    return tokenize(
        world["ledger"],
        party_id=party,
        pan=pan,
        exp_month=12,
        exp_year=2030,
        cvc="123",
        funding="credit",
        today=DAY,
        save=save,
    )


# The vault ---------------------------------------------------------------------------------


def test_card_checks():
    assert luhn_ok(VISA) and not luhn_ok("4242424242424241")
    assert brand_of("5555555555554444") == "Mastercard" and brand_of("378282246310005") == (
        "American Express"
    )
    assert check_card("4242 4242 4242 4242", 12, 30, "123", DAY) == VISA
    for pan, m, y, cvc in (
        ("4242424242424241", 12, 2030, "123"),
        (VISA, 11, 2026, "123"),
        (VISA, 12, 2030, "12"),
        ("9999999999999995", 12, 2030, "123"),
    ):
        with pytest.raises(CardRefused):
            check_card(pan, m, y, cvc, DAY)


def test_vault_seals_and_logs_and_no_one_else_reads_it(world):
    _, party = household(world)
    token = vaulted(world, party)
    assert token.startswith("tok_v_") and VISA not in token
    with world["ledger"].begin() as c:
        c.execute(text("SET LOCAL ROLE upp_vault"))
        sealed = c.execute(
            text("SELECT sealed_pan FROM vault.card WHERE token = :t"), {"t": token}
        ).scalar()
    assert bytes(sealed).startswith(b"UPE1") and VISA.encode() not in bytes(sealed)
    assert open_card(world["ledger"], token, "test") == VISA
    actions = q(
        world,
        "SELECT string_agg(action, ',' ORDER BY at) FROM vault.access_event WHERE token = :t",
        t=token,
    )
    assert actions == "sealed,opened"
    for role in ("upp_app", "upp_ledger_writer"):
        with pytest.raises(DBAPIError, match="permission denied"), world["ledger"].begin() as c:
            c.execute(text(f"SET LOCAL ROLE {role}"))
            c.execute(text("SELECT sealed_pan FROM vault.card LIMIT 1"))
    # What the platform may know about the card, without its number.
    with world["ledger"].begin() as c:
        c.execute(text("SET LOCAL ROLE upp_app"))
        facts = c.execute(text("SELECT * FROM vault.card_facts(:t)"), {"t": token}).mappings().one()
    assert facts["last4"] == "4242" and facts["brand"] == "Visa"
    with pytest.raises(DBAPIError, match="sealed once"), world["ledger"].begin() as c:
        c.execute(text("SET LOCAL ROLE upp_vault"))
        c.execute(text("UPDATE vault.card SET last4 = '0000' WHERE token = :t"), {"t": token})


def test_vaulted_card_pays_and_test_decline_card_declines(world):
    a, party = household(world)
    ok = charge_card(
        world["ledger"], a, amount=Decimal("90.00"), token=vaulted(world, party), received_on=DAY
    )
    assert ok.status == "captured"
    assert q(world, "SELECT reference FROM ledger.payment WHERE id = :p", p=ok.payment_id) == (
        "Visa ending 4242"
    )
    bad = charge_card(
        world["ledger"],
        a,
        amount=Decimal("90.00"),
        token=vaulted(world, party, "4000000000000002"),
        received_on=DAY,
    )
    assert bad.status == "declined" and bad.decline_reason == "Declined by the card's bank"


def test_removed_card_cannot_be_used(world):
    a, party = household(world)
    token = vaulted(world, party, save=True)
    assert remove(world["ledger"], token, party)
    with pytest.raises(Exception, match="no longer on file"):
        charge_card(world["ledger"], a, amount=Decimal("10.00"), token=token, received_on=DAY)


# Risk rules --------------------------------------------------------------------------------


def test_largest_payment_is_held_before_the_processor(world):
    a, party = household(world)
    r = charge_card(
        world["ledger"], a, amount=Decimal("5000.01"), token=vaulted(world, party), received_on=DAY
    )
    assert r.status == "declined" and r.decline_reason.startswith("Held: more than the $5,000.00")
    assert (
        q(world, "SELECT processor_ref FROM payments.intent WHERE id = :i", i=r.intent_id) is None
    )


def test_repeated_declines_are_held(world):
    a, party = household(world)
    for _ in range(3):
        r = charge_card(
            world["ledger"],
            a,
            amount=Decimal("20.00"),
            token=vaulted(world, party, "4000000000009995"),
            received_on=DAY,
        )
        assert r.decline_reason == "Not enough funds on the card"
    r = charge_card(
        world["ledger"], a, amount=Decimal("20.00"), token=vaulted(world, party), received_on=DAY
    )
    assert r.decline_reason == "Held: too many declined cards from this household today"


def test_too_many_different_cards_are_held(world):
    a, party = household(world)
    for pan in (VISA, "5555555555554444", "4000056655665556"):
        assert (
            charge_card(
                world["ledger"],
                a,
                amount=Decimal("5.00"),
                token=vaulted(world, party, pan),
                received_on=DAY,
            ).status
            == "captured"
        )
    r = charge_card(
        world["ledger"],
        a,
        amount=Decimal("5.00"),
        token=vaulted(world, party, "5105105105105100"),
        received_on=DAY,
    )
    assert r.decline_reason == "Held: too many different cards from this household today"


# Onboarding -------------------------------------------------------------------------------


def signed_in(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_onboarding_gates_cards_and_flags_direct_agreement(world):
    team = signed_in(world)
    page = team.get("/team/card-payments/onboarding").text
    assert '<h1 class="serif">Card Onboarding</h1>' in page
    off = team.post("/team/card-payments/onboarding/cards", data={"csrf": csrf(page), "on": "no"})
    assert "Card payments are off" in off.text
    a, _party = household(world)
    with pytest.raises(CardsUnavailable):
        charge_card(
            world["ledger"], a, amount=Decimal("5.00"), token="tok_visa_4242", received_on=DAY
        )
    # Remove every owner: cards cannot be turned back on until someone controls the business.
    for oid in re.findall(r"onboarding/owners/([0-9a-f-]+)/remove", off.text):
        team.post(
            f"/team/card-payments/onboarding/owners/{oid}/remove", data={"csrf": csrf(off.text)}
        )
    page = team.get("/team/card-payments/onboarding").text
    assert "<li>Owners and a controlling person</li>" in page
    refused = team.post(
        "/team/card-payments/onboarding/cards", data={"csrf": csrf(page), "on": "yes"}
    )
    assert "Still needed: owners and a controlling person." in refused.text
    team.post(
        "/team/card-payments/onboarding/owners",
        data={
            "csrf": csrf(page),
            "name": "A. Member",
            "title": "Manager",
            "ownership_pct": "60",
            "controls": "yes",
        },
    )
    over = team.post(
        "/team/card-payments/onboarding/owners",
        data={"csrf": csrf(page), "name": "B. Member", "ownership_pct": "50", "controls": "no"},
    )
    assert "cannot add up to more than 100%" in over.text
    form = {
        "csrf": csrf(page),
        "legal_name": "Demonstration Community LLC",
        "tax_id_last4": "0000",
        "settlement_account_id": re.search(r'<option value="([0-9a-f-]{36})"', page).group(1),
        "annual_card_volume": "1,250,000",
        "largest_payment": "5000",
    }
    saved = team.post("/team/card-payments/onboarding", data=form)
    assert "signs its own agreement with the acquirer" in saved.text
    on = team.post("/team/card-payments/onboarding/cards", data={"csrf": csrf(page), "on": "yes"})
    assert "Card payments are on" in on.text
    assert q(
        world,
        "SELECT direct_agreement FROM payments.merchant WHERE property_id = :p",
        p=world["prop"],
    )
    bad_tax = team.post(
        "/team/card-payments/onboarding", data={**form, "tax_id_last4": "12-3456789"}
    )
    assert "last four digits" in bad_tax.text


def test_risk_panel_and_rule_change(world):
    team = signed_in(world)
    page = team.get("/team/card-payments").text
    assert "<h2>Risk</h2>" in page and "held by a rule" in page
    r = team.post(
        "/team/card-payments/rules/largest_payment",
        data={"csrf": csrf(page), "threshold": "7500", "active": "yes"},
    )
    assert "Risk rule saved" in r.text
    assert (
        q(world, "SELECT threshold FROM payments.risk_rule WHERE code = 'largest_payment'") == 7500
    )


def test_resident_enters_saves_reuses_and_removes_a_card(world):
    team = signed_in(world)
    bill = team.get("/team/billing").text
    month = re.search(r'name="month" value="([0-9-]+)"', bill)
    if month:
        team.post("/team/billing/run", data={"csrf": csrf(bill), "month": month.group(1)})
    for login, _home in world["logins"]:
        me = signed_in(world, login)
        pay = me.get("/pay").text
        if "all paid up" not in pay:
            break
    else:
        raise AssertionError("no owing demo household")
    assert 'autocomplete="cc-number"' in pay and "We never keep the security code." in pay
    amount = re.search(r'name="amount" value="([0-9.]+)"', pay).group(1)
    half = f"{Decimal(amount) / 2:.2f}"
    wrong = me.post(
        "/pay",
        data={
            "csrf": csrf(pay),
            "amount": half,
            "method": "card",
            "card": "new",
            "card_number": "4242 4242 4242 4241",
            "exp": "12/30",
            "cvc": "123",
        },
    )
    assert "That card number is not right." in wrong.text
    done = me.post(
        "/pay",
        data={
            "csrf": csrf(pay),
            "amount": half,
            "method": "card",
            "card": "new",
            "card_number": "4242 4242 4242 4242",
            "exp": "12/30",
            "cvc": "123",
            "save": "yes",
        },
    )
    assert "Thank you" in done.text
    pay = me.get("/pay").text
    token = re.search(r'name="card" value="(tok_v_[^"]+)"', pay).group(1)
    assert "Visa ending 4242" in pay and "4242424242424242" not in pay
    again = me.post(
        "/pay", data={"csrf": csrf(pay), "amount": "1.00", "method": "card", "card": token}
    )
    assert "Thank you" in again.text
    removed = me.post(f"/pay/cards/{token}/remove", data={"csrf": csrf(pay)})
    assert "That card is no longer saved." in removed.text
    assert token not in me.get("/pay").text
