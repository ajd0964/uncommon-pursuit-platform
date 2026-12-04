"""The Phase 0 exit gate: four scenarios on one journal.

Roadmap v05, Phase 0 exit gate: "the single journal passes four scenarios (a guest folio
with a split to a company account, a lot-rent cycle with a late fee and a partial
payment, a CAM reconciliation, and an owner distribution), or the fallback of separate
journals under one identity model is chosen."

Every scenario posts through the forked library into the one ledger schema, under the
integrity triggers and the chain, with its subledger context recorded in the same
database transaction. Subledger balances are read from the journal, never kept apart.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

import pytest
from python_accounting.database.session import get_session
from python_accounting.models import Assignment
from python_accounting.transactions import (
    ClientInvoice,
    ClientReceipt,
    JournalEntry,
    SupplierBill,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.entity import EntityKind, create_entity
from upp.identity.service import create_organization, create_person
from upp.ledger import ledger_engine, unit_of_work, verify_chain
from upp.ledger.books import open_books, post, post_intercompany

D = Decimal


@pytest.fixture
def platform(ledger_url):
    """The platform side: entities and parties, committed."""
    url = ledger_url.render_as_string(hide_password=False)
    plain = create_engine(url)
    with Session(plain) as s:

        def ent(code, name, kind):
            return create_entity(s, shortcode=code, legal_name=name, kind=kind).id

        ids = {
            "owner": ent("KE", "Kingsbrook Estates MHC - Michigan, LLC", EntityKind.SPE),
            "kingsbrook": ent("KEP", "Kingsbrook Estates", EntityKind.PROPERTY),
            "hotel": ent("UH", "The Uncommon Hotel", EntityKind.PROPERTY),
            "plaza": ent("MXP", "Market Plaza", EntityKind.PROPERTY),
            "resident": create_person(s, "Dana", "Reyes"),
            "guest": create_person(s, "Lee", "Park"),
            "acme": create_organization(s, "Acme Consulting"),
            "tenant": create_organization(s, "Corner Bakery LLC"),
        }
        s.commit()
    plain.dispose()
    engine = ledger_engine(url)
    yield engine, ids
    engine.dispose()


def lines(engine, sql, **params):
    with engine.connect() as c:
        return c.execute(text(sql), params)


def balance(engine, where: str, **params) -> Decimal:
    """Sum of signed journal lines (debit positive) matching a condition."""
    return D(
        lines(
            engine,
            f"SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE {where}",
            **params,
        ).scalar_one()
    )


def account_balance(engine, account) -> Decimal:
    return balance(engine, "account_id = :a", a=account.id)


def assert_books_balance(engine):
    rows = lines(
        engine,
        "SELECT entity_id, sum(signed_amount) FROM ledger.journal_line GROUP BY entity_id",
    ).all()
    assert rows, "no postings"
    for entity_id, total in rows:
        assert entity_id is not None, "a posting has no platform entity"
        assert D(total) == 0, f"books of {entity_id} do not balance: {total}"


# Scenario 1 -----------------------------------------------------------------------------


def lot_rent_cycle(engine, ids):
    """A month of lot rent, a late fee and a partial payment, for one resident."""
    s = get_session(engine)
    b = open_books(s, ids["kingsbrook"], "Kingsbrook Estates")
    ctx = dict(property_id=ids["kingsbrook"], party_id=ids["resident"])
    rent = post(
        s,
        ClientInvoice,
        b["Resident receivables"],
        [(b["Lot rent"], "650.00")],
        narration="December lot rent, lot A-001",
        subledger="receivables",
        **ctx,
    )
    fee = post(
        s,
        ClientInvoice,
        b["Resident receivables"],
        [(b["Late fees"], "50.00")],
        narration="Late fee",
        subledger="receivables",
        **ctx,
    )
    pay = post(
        s,
        ClientReceipt,
        b["Resident receivables"],
        [(b["Operating bank"], "400.00")],
        narration="Partial payment",
        subledger="receivables",
        **ctx,
    )
    s.add(
        Assignment(
            assignment_date=datetime.now(),
            transaction_id=pay.id,
            assigned_id=rent.id,
            assigned_type=rent.__class__.__name__,
            entity_id=b.ledger_entity.id,
            amount=D("400.00"),
        )
    )
    s.commit()
    return s, b, rent, fee, pay


def test_scenario_lot_rent_cycle_with_late_fee_and_partial_payment(platform):
    engine, ids = platform
    s, b, rent, fee, pay = lot_rent_cycle(engine, ids)

    resident = balance(
        engine,
        "subledger = 'receivables' AND party_id = :p AND account_type = 'RECEIVABLE'",
        p=ids["resident"],
    )
    assert resident == D("300.00")
    assert account_balance(engine, b["Resident receivables"]) == resident  # view = GL
    assert account_balance(engine, b["Lot rent"]) == D("-650.00")
    assert account_balance(engine, b["Late fees"]) == D("-50.00")
    assert account_balance(engine, b["Operating bank"]) == D("400.00")
    # The payment is applied to the rent: 250 of rent and the 50 fee remain open.
    assert rent.cleared(s) == D("400.00")
    assert fee.cleared(s) == 0
    assert pay.balance(s) == 0
    s.close()


# Scenario 2 -----------------------------------------------------------------------------


def guest_folio(engine, ids):
    """A two-night stay: the room is routed to the guest's company, the dinner stays on the
    guest's own folio and is paid by card at checkout."""
    s = get_session(engine)
    b = open_books(s, ids["hotel"], "The Uncommon Hotel")
    stay = uuid.uuid4()  # the reservation agreement
    room = post(
        s,
        ClientInvoice,
        b["City ledger"],
        [(b["Rooms revenue"], "150.00"), (b["Rooms revenue"], "150.00")],
        narration="Room 412, 2 nights",
        subledger="city_ledger",
        property_id=ids["hotel"],
        party_id=ids["acme"],
        agreement_id=stay,
        folio_window="B",
    )
    dinner = post(
        s,
        ClientInvoice,
        b["Guest ledger"],
        [(b["Food and beverage revenue"], "80.00")],
        narration="Dinner, charged to room",
        subledger="folio",
        property_id=ids["hotel"],
        party_id=ids["guest"],
        agreement_id=stay,
        folio_window="A",
    )
    card = post(
        s,
        ClientReceipt,
        b["Guest ledger"],
        [(b["Operating bank"], "80.00")],
        narration="Card at checkout",
        subledger="folio",
        property_id=ids["hotel"],
        party_id=ids["guest"],
        agreement_id=stay,
        folio_window="A",
    )
    s.commit()
    return s, b, stay, room, dinner, card


def test_scenario_guest_folio_split_to_a_company_account(platform):
    engine, ids = platform
    s, b, stay, *_ = guest_folio(engine, ids)

    windows = dict(
        lines(
            engine,
            "SELECT folio_window, sum(signed_amount) FROM ledger.journal_line "
            "WHERE agreement_id = :a AND account_type = 'RECEIVABLE' GROUP BY folio_window",
            a=stay,
        ).all()
    )
    assert {k: D(v) for k, v in windows.items()} == {"A": D("0.00"), "B": D("300.00")}
    company = balance(
        engine,
        "subledger = 'city_ledger' AND party_id = :p AND account_type = 'RECEIVABLE'",
        p=ids["acme"],
    )
    assert company == account_balance(engine, b["City ledger"]) == D("300.00")
    assert account_balance(engine, b["Guest ledger"]) == 0
    assert account_balance(engine, b["Rooms revenue"]) == D("-300.00")
    assert account_balance(engine, b["Food and beverage revenue"]) == D("-80.00")
    s.close()


# Scenario 3 -----------------------------------------------------------------------------

TENANT_SHARE = D("0.50")


def cam_reconciliation(engine, ids):
    """A year of estimated CAM billed monthly, the actual common-area costs, and the
    true-up computed from the journal and billed."""
    s = get_session(engine)
    b = open_books(s, ids["plaza"], "Market Plaza")
    ctx = dict(property_id=ids["plaza"], party_id=ids["tenant"])
    for month in range(1, 13):
        post(
            s,
            ClientInvoice,
            b["Tenant receivables"],
            [(b["CAM recoveries"], "500.00")],
            narration=f"CAM estimate, month {month}",
            subledger="recoveries",
            **ctx,
        )
    post(
        s,
        SupplierBill,
        b["Vendor payables"],
        [(b["Common area expense"], "9600.00"), (b["Common area expense"], "4800.00")],
        narration="Landscaping, snow, common utilities",
        subledger="payables",
        property_id=ids["plaza"],
    )
    s.commit()

    actual = balance(
        engine, "entity_id = :e AND account_id = :a", e=ids["plaza"], a=b["Common area expense"].id
    )
    billed = -balance(
        engine,
        "subledger = 'recoveries' AND party_id = :p AND account_id = :a",
        p=ids["tenant"],
        a=b["CAM recoveries"].id,
    )
    true_up = (actual * TENANT_SHARE - billed).quantize(D("0.01"))
    post(
        s,
        ClientInvoice,
        b["Tenant receivables"],
        [(b["CAM recoveries"], true_up)],
        narration="Annual CAM reconciliation",
        subledger="recoveries",
        **ctx,
    )
    s.commit()
    return s, b, actual, billed, true_up


def test_scenario_cam_reconciliation(platform):
    engine, ids = platform
    s, b, actual, billed, true_up = cam_reconciliation(engine, ids)
    assert actual == D("14400.00")
    assert billed == D("6000.00")
    assert true_up == D("1200.00")
    recovered = -balance(
        engine,
        "subledger = 'recoveries' AND party_id = :p AND account_id = :a",
        p=ids["tenant"],
        a=b["CAM recoveries"].id,
    )
    assert recovered == actual * TENANT_SHARE
    assert account_balance(engine, b["Tenant receivables"]) == D("7200.00")
    s.close()


# Scenario 4 -----------------------------------------------------------------------------


def owner_distribution(engine, ids):
    """The property declares a distribution to its owner. Each half is in its own entity's
    books, both are written in one database transaction, and they eliminate on
    consolidation."""
    with unit_of_work(engine, sessions=2) as (s_prop, s_owner):
        prop = open_books(s_prop, ids["kingsbrook"], "Kingsbrook Estates")
        owner = open_books(s_owner, ids["owner"], "Kingsbrook Estates MHC - Michigan, LLC")
        t_prop, t_owner = post_intercompany(
            s_prop,
            s_owner,
            kind=JournalEntry,
            narration="Q4 owner distribution",
            from_main=prop["Due to affiliates"],
            from_lines=[(prop["Owner distributions"], "10000.00")],
            to_main=owner["Due from affiliates"],
            to_lines=[(owner["Investment income"], "10000.00")],
        )
        accounts = {
            "prop_distributions": prop["Owner distributions"].id,
            "prop_due_to": prop["Due to affiliates"].id,
            "owner_due_from": owner["Due from affiliates"].id,
            "owner_income": owner["Investment income"].id,
        }
        result = (accounts, t_prop.id, t_owner.id)
    return result


def test_scenario_owner_distribution(platform):
    engine, ids = platform
    acct, t_prop, t_owner = owner_distribution(engine, ids)

    def bal(key):
        return balance(engine, "account_id = :a", a=acct[key])

    assert bal("prop_distributions") == D("10000.00")
    assert bal("prop_due_to") == D("-10000.00")
    assert bal("owner_due_from") == D("10000.00")
    assert bal("owner_income") == D("-10000.00")
    # Consolidation: the intercompany pair eliminates to nothing.
    assert (
        balance(
            engine,
            "subledger = 'intercompany' AND account_type IN ('CURRENT_ASSET', 'CURRENT_LIABILITY')",
        )
        == 0
    )
    pairs = lines(
        engine,
        "SELECT transaction_id, counterpart_transaction_id "
        "FROM ledger.posting_context WHERE subledger = 'intercompany' "
        "ORDER BY transaction_id",
    ).all()
    assert pairs == [(t_prop, t_owner), (t_owner, t_prop)]


class Abort(Exception):
    pass


def test_an_intercompany_entry_is_both_halves_or_neither(platform):
    engine, ids = platform
    with pytest.raises(Abort), unit_of_work(engine, sessions=2) as (s_prop, s_owner):
        prop = open_books(s_prop, ids["kingsbrook"], "Kingsbrook Estates")
        owner = open_books(s_owner, ids["owner"], "Kingsbrook Estates MHC - Michigan, LLC")
        post_intercompany(
            s_prop,
            s_owner,
            kind=JournalEntry,
            narration="Distribution",
            from_main=prop["Due to affiliates"],
            from_lines=[(prop["Owner distributions"], "1")],
            to_main=owner["Due from affiliates"],
            to_lines=[(owner["Investment income"], "1")],
        )
        raise Abort  # anything failing before the end of the unit of work
    assert lines(engine, "SELECT count(*) FROM ledger.ledger").scalar_one() == 0
    assert lines(engine, "SELECT count(*) FROM ledger.chain").scalar_one() == 0


# All four on one journal ------------------------------------------------------------------


def test_all_four_scenarios_share_one_journal_and_every_book_balances(platform):
    engine, ids = platform
    lot_rent_cycle(engine, ids)[0].close()
    guest_folio(engine, ids)[0].close()
    cam_reconciliation(engine, ids)[0].close()
    # The distribution needs Kingsbrook's existing books, so it uses a fresh entity pair.
    with Session(create_engine(engine.url)) as s:
        ids = dict(ids)
        ids["kingsbrook"] = create_entity(
            s, shortcode="KEP2", legal_name="Kingsbrook Phase II", kind=EntityKind.PROPERTY
        ).id
        s.commit()
    owner_distribution(engine, ids)

    assert_books_balance(engine)
    with engine.connect() as c:
        entities = c.execute(text("SELECT count(DISTINCT entity_id) FROM ledger.journal_line"))
        assert entities.scalar_one() == 5
        assert (
            c.execute(
                text("SELECT count(*) FROM ledger.journal_line WHERE subledger IS NULL")
            ).scalar_one()
            == 0
        )
        assert verify_chain(c) == []
        links = c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one()
        rows = c.execute(text("SELECT count(*) FROM ledger.ledger")).scalar_one()
        assert links == rows > 0
