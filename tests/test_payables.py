"""Accounts payable and vendor payments (decision 0050): the seven stages Ara set on
2026-12-08 (receipt of invoice, approval of invoice, entry of invoice, request for payment,
approval of payment, payment issued, invoice marked paid), a Nacha file for direct ACH, the
payables network path, vendor bank accounts verified by a call, holds that tell the vendor,
and returns. Synthetic community and vendors; simulated bank and network; no money moves."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.payables import nacha
from upp.payables import service as ap
from upp.payables.bank import BankRefused
from upp.web.demo import build

DB = "upp_test_payables"
DAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
ODFI = "011000015"  # a routing number with a valid check digit (synthetic use only)
VENDOR_BANK = "021000021"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    with plain.begin() as c:
        prop = c.execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1")).scalar()
        people = [
            c.execute(
                text(
                    "INSERT INTO identity.party (kind, given_name, family_name, "
                    "registered_entity_id) VALUES ('person', :g, 'Clerk', :p) RETURNING id"
                ),
                {"g": g, "p": prop},
            ).scalar_one()
            for g in ("Ada", "Ben", "Cyd")
        ]
        funding = c.execute(
            text(
                "SELECT id FROM ledger.bank_account WHERE entity_id = :p AND purpose = 'operating'"
            ),
            {"p": prop},
        ).scalar_one()
        vendors = dict(
            c.execute(
                text(
                    "SELECT p.organization_name, v.id FROM service.vendor v JOIN identity.party p "
                    "ON p.id = v.party_id"
                )
            ).all()
        )
    ap.set_origination(
        ledger,
        property_id=prop,
        rail="ach",
        funding_account_id=funding,
        odfi_routing=ODFI,
        odfi_name="Demonstration Bank",
        company_id="1234567890",
        company_name="KINGSBROOK EST",
    )
    yield {
        "plain": plain,
        "ledger": ledger,
        "prop": prop,
        "funding": funding,
        "ada": people[0],
        "ben": people[1],
        "cyd": people[2],
        "vendors": vendors,
        **demo,
    }
    plain.dispose()
    ledger.dispose()


def q(world, sql, **params):
    with world["ledger"].connect() as c:
        return c.execute(text(sql), params).scalar()


def account_balance(world, name: str) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.account a ON a.id = j.account_id JOIN ledger.entity_book eb "
        "ON eb.ledger_entity_id = a.entity_id WHERE eb.entity_id = :p AND lower(a.name) = :n",
        p=world["prop"],
        n=name.lower(),
    )


_n = iter(range(1000, 9999))


def on_test_calendar(world):
    """Acknowledgments are stamped by the clock; put them on this module's own calendar (DAY)
    so the 48-hour acknowledgment measure does not depend on the day the suite runs."""
    with world["plain"].begin() as c:
        c.execute(text("UPDATE payables.bill SET acknowledged_at = received_on + time '09:00'"))


def invoice(world, vendor="Demo Plumbing Co.", amount="300.00", by=None, bill_date=DAY):
    b = ap.receive_invoice(
        world["ledger"],
        property_id=world["prop"],
        vendor_id=world["vendors"][vendor],
        number=f"INV-{next(_n)}",
        bill_date=bill_date,
        received_on=bill_date,
        amount=Decimal(amount),
        by_party=by or world["ada"],
    )
    on_test_calendar(world)
    return b


def through_entry(world, vendor="Demo Plumbing Co.", amount="300.00", principal=False):
    b = invoice(world, vendor, amount)
    ap.approve_invoice(world["ledger"], b, by_party=world["ben"], is_principal=principal, today=DAY)
    ap.enter_invoice(
        world["ledger"],
        b,
        lines=[ap.Line("Repairs and maintenance", Decimal(amount), "Service call")],
        by_party=world["ben"],
    )
    return b


def ready_bank(world, vendor="Demo Plumbing Co.", account="000123456789"):
    vid = world["vendors"][vendor]
    bid = ap.add_bank(
        world["ledger"],
        vendor_id=vid,
        property_id=world["prop"],
        routing=VENDOR_BANK,
        account=account,
        account_type="checking",
        holder_name=vendor,
        source="vendor_form",
        by_party=world["ada"],
    )
    ap.verify_bank(
        world["ledger"], bid, by_party=world["ben"], note="Confirmed with the owner", now=NOW
    )
    return bid


def status(world, bill_id) -> str:
    return q(world, "SELECT status::text FROM payables.bill WHERE id = :b", b=bill_id)


# The Nacha file -----------------------------------------------------------------------------


def test_routing_check_digit():
    assert nacha.routing_ok(ODFI) and nacha.routing_ok(VENDOR_BANK)
    assert not nacha.routing_ok("011000016") and not nacha.routing_ok("12345678")


def test_nacha_file_layout():
    origin = nacha.Origin(ODFI, "Demonstration Bank", "1234567890", "KINGSBROOK EST")
    credits = [
        nacha.Credit(
            VENDOR_BANK, "000123456789", "checking", Decimal("300.00"), "Plumbing", "v1", "INV 1"
        ),
        nacha.Credit(ODFI, "55551234", "savings", Decimal("1250.10"), "Electric", "v2", "INV 2"),
    ]
    body, traces = nacha.build(origin, credits, effective=DAY, created=datetime(2026, 12, 8, 9, 30))
    lines = body.splitlines()
    assert all(len(x) == 94 for x in lines)
    assert len(lines) % 10 == 0
    assert lines[0].startswith("101 011000015 011000015261208")
    assert lines[1][:4] == "5220" and lines[1][50:53] == "CCD" and lines[1][53:63] == "VENDOR PMT"
    assert lines[2][1:3] == "22" and lines[2][29:39] == "0000030000"
    assert lines[3].startswith("705INV 1")
    assert lines[4][1:3] == "32" and lines[4][29:39] == "0000125010"
    batch = lines[6]
    assert batch[:4] == "8220" and batch[4:10] == "000004"
    assert int(batch[10:20]) == 2100002 + 1100001
    assert int(batch[32:44]) == 155010 and int(batch[20:32]) == 0
    assert lines[7][:1] == "9" and lines[7][7:13] == "000001"
    assert traces == ["011000010000001", "011000010000002"]
    assert lines[9] == "9" * 94


def test_remittance_line_fits_80():
    many = [f"INV-{i:05d}" for i in range(30)]
    assert len(nacha.remittance_line(many)) <= 80
    assert nacha.remittance_line(["A1", "B2"]) == "INV A1 B2"


# Vendor bank accounts -----------------------------------------------------------------------


def test_bank_account_is_sealed_and_verified_by_another_person(world):
    vid = world["vendors"]["Demo Heating & Cooling"]
    told = q(
        world,
        "SELECT count(*) FROM payables.notice WHERE vendor_id = :v AND kind = 'bank_added'",
        v=vid,
    )
    bid = ap.add_bank(
        world["ledger"],
        vendor_id=vid,
        property_id=world["prop"],
        routing=VENDOR_BANK,
        account="9876543210",
        account_type="checking",
        holder_name="Demo Heating & Cooling",
        source="email",
        by_party=world["ada"],
    )
    token = q(world, "SELECT token FROM payables.vendor_bank WHERE id = :b", b=bid)
    raw = q(world, "SELECT sealed_account FROM vault.bank_account WHERE token = :t", t=token)
    assert b"9876543210" not in bytes(raw)
    assert q(world, "SELECT last4 FROM vault.bank_account WHERE token = :t", t=token) == "3210"
    # The vendor is told at the email on the register.
    assert (
        q(
            world,
            "SELECT count(*) FROM payables.notice WHERE vendor_id = :v AND kind = 'bank_added'",
            v=vid,
        )
        == told + 1
    )
    with pytest.raises(ap.Refused, match="Someone other"):
        ap.verify_bank(world["ledger"], bid, by_party=world["ada"], note="Called", now=NOW)
    ap.verify_bank(world["ledger"], bid, by_party=world["ben"], note="Called Pat", now=NOW)
    row = q(world, "SELECT verified_phone FROM payables.vendor_bank WHERE id = :b", b=bid)
    assert row == q(world, "SELECT phone FROM service.vendor WHERE id = :v", v=vid)
    with world["ledger"].connect() as c:
        b = ap.current_bank(c, vid)
    assert ap.bank_state(b, NOW) == "cooling"
    assert ap.bank_state(b, NOW + timedelta(hours=73)) == "ready"


def test_bad_bank_details_are_refused(world):
    with pytest.raises(BankRefused, match="routing"):
        ap.add_bank(
            world["ledger"],
            vendor_id=world["vendors"]["Demo Electric LLC"],
            property_id=world["prop"],
            routing="123456789",
            account="12345678",
            account_type="checking",
            holder_name="x",
            source="phone",
            by_party=world["ada"],
        )


# The seven stages ------------------------------------------------------------------------------


def test_receipt_acknowledges_and_refuses_a_duplicate(world):
    vid = world["vendors"]["Demo Electric LLC"]
    b = ap.receive_invoice(
        world["ledger"],
        property_id=world["prop"],
        vendor_id=vid,
        number="E-77",
        bill_date=DAY,
        received_on=DAY,
        amount=Decimal("80.00"),
        by_party=world["ada"],
    )
    assert status(world, b) == "received"
    assert q(world, "SELECT due_on FROM payables.bill WHERE id = :b", b=b) == DAY + timedelta(30)
    words = q(
        world,
        "SELECT m.body FROM payables.notice n JOIN comms.message m ON m.id = n.message_id "
        "WHERE n.bill_id = :b AND n.kind = 'acknowledged'",
        b=b,
    )
    assert "We received invoice E-77" in words
    with pytest.raises(ap.Refused, match="already received"):
        ap.receive_invoice(
            world["ledger"],
            property_id=world["prop"],
            vendor_id=vid,
            number="E-77",
            bill_date=DAY,
            received_on=DAY,
            amount=Decimal("80.00"),
            by_party=world["ben"],
        )


def test_approval_needs_another_person_and_the_principal_above_authority(world):
    b = invoice(world, amount="900.00")
    with pytest.raises(ap.Refused, match="Someone other"):
        ap.approve_invoice(world["ledger"], b, by_party=world["ada"], is_principal=True, today=DAY)
    with pytest.raises(ap.Refused, match="Principal approves"):
        ap.approve_invoice(world["ledger"], b, by_party=world["ben"], is_principal=False, today=DAY)
    basis = ap.approve_invoice(
        world["ledger"], b, by_party=world["ben"], is_principal=True, today=DAY
    )
    assert "Principal" in basis and status(world, b) == "approved"
    small = invoice(world, amount="120.00")
    basis = ap.approve_invoice(
        world["ledger"], small, by_party=world["ben"], is_principal=False, today=DAY
    )
    assert "$500.00" in basis


def test_entry_posts_to_vendor_payables_and_lines_must_equal_the_invoice(world):
    b = invoice(world, "Demo Electric LLC", amount="250.00")
    with pytest.raises(ap.Refused, match="Only an approved"):
        ap.enter_invoice(
            world["ledger"], b, lines=[ap.Line("Utilities", Decimal("250"))], by_party=world["ben"]
        )
    ap.approve_invoice(world["ledger"], b, by_party=world["ben"], is_principal=False, today=DAY)
    with pytest.raises(ap.Refused, match="come to"):
        ap.enter_invoice(
            world["ledger"], b, lines=[ap.Line("Utilities", Decimal("200"))], by_party=world["ben"]
        )
    before = account_balance(world, "Vendor payables")
    ap.enter_invoice(
        world["ledger"],
        b,
        lines=[
            ap.Line("Utilities", Decimal("150")),
            ap.Line("Common area expense", Decimal("100")),
        ],
        by_party=world["cyd"],
    )
    assert status(world, b) == "entered"
    assert account_balance(world, "Vendor payables") - before == Decimal("-250.00")


def test_direct_ach_from_request_to_paid(world):
    bills = [through_entry(world, "Demo Plumbing Co.", a) for a in ("300.00", "45.50")]
    ready_bank(world)
    later = NOW + timedelta(hours=73)
    # Stage 4: request for payment.
    run = ap.request_payment(
        world["ledger"],
        property_id=world["prop"],
        pay_on=DAY + timedelta(30),
        by_party=world["ada"],
        now=later,
    )
    assert all(status(world, b) == "requested" for b in bills)
    # Stage 5: approval of payment, by someone else.
    with pytest.raises(ap.Refused, match="Someone other"):
        ap.approve_payment(world["ledger"], run, by_party=world["ada"], now=later)
    with pytest.raises(ap.Refused, match="Only an approved"):
        ap.issue_payment(world["ledger"], run, by_party=world["ben"], now=later)
    ap.approve_payment(world["ledger"], run, by_party=world["ben"], now=later)
    assert all(status(world, b) == "payment_approved" for b in bills)
    # Stage 6: payment issued.
    payables_before = account_balance(world, "Vendor payables")
    issued = ap.issue_payment(world["ledger"], run, by_party=world["cyd"], now=later)
    assert issued.file_body and issued.acknowledgment.startswith("ack_")
    lines = issued.file_body.splitlines()
    plumbing = [x for x in lines if x.startswith("6")]
    assert len(plumbing) == 1 and plumbing[0][29:39] == "0000034550"
    assert "000123456789" in plumbing[0]
    assert all(status(world, b) == "issued" for b in bills)
    assert account_balance(world, "Vendor payables") - payables_before == Decimal("345.50")
    assert account_balance(world, "Vendor payments in transit") == Decimal("-345.50")
    # The file is not stored, but it can be rebuilt from the vault and proven by its hash.
    assert ap.ach_file(world["ledger"], run) == issued.file_body
    remit = q(
        world,
        "SELECT m.body FROM payables.notice n JOIN comms.message m ON m.id = n.message_id "
        "WHERE n.kind = 'remittance' ORDER BY n.at DESC LIMIT 1",
    )
    assert "$345.50 by ACH to your account ending 6789" in remit
    # Stage 7: marked paid when the money leaves the funding account.
    bank_before = account_balance(world, "Operating bank")
    ap.mark_paid(world["ledger"], run, on=DAY + timedelta(25))
    assert all(status(world, b) == "paid" for b in bills)
    assert account_balance(world, "Vendor payments in transit") == Decimal("0.00")
    assert account_balance(world, "Operating bank") - bank_before == Decimal("-345.50")
    with world["ledger"].connect() as c:
        assert "cleared" in ap.where_it_stands(c, bills[0], DAY)
        m = ap.measures(c, [world["prop"]], DAY)
    assert m["on_terms_pct"] == 100 and m["acknowledged_pct"] == 100


def test_a_vendor_without_a_w9_or_verified_bank_is_not_paid(world):
    lawn = through_entry(world, "Demo Lawn & Snow", "60.00")  # no W-9 on file
    appliance = through_entry(world, "Demo Appliance Service", "70.00")  # no bank on file
    with world["ledger"].connect() as c:
        groups = {
            g["vendor_name"]: g
            for g in ap.candidates(c, world["prop"], DAY + timedelta(30), "ach", NOW)
        }
    assert groups["Demo Lawn & Snow"]["stop"] == "No W-9 on file"
    assert groups["Demo Appliance Service"]["stop"] == "No bank account on file"
    assert status(world, lawn) == "entered" and status(world, appliance) == "entered"


def test_hold_tells_the_vendor_why_and_when(world):
    b = invoice(world, "Demo Electric LLC", "95.00")
    ap.hold_bill(
        world["ledger"],
        b,
        why="We are waiting on the inspector's sign-off for the panel.",
        until=DAY + timedelta(40),
        by_party=world["ben"],
        today=DAY,
    )
    assert status(world, b) == "held"
    words = q(
        world,
        "SELECT m.body FROM payables.notice n JOIN comms.message m ON m.id = n.message_id "
        "WHERE n.bill_id = :b AND n.kind = 'delayed'",
        b=b,
    )
    assert "inspector's sign-off" in words and "hear it from us first" in words
    ap.release_hold(world["ledger"], b, by_party=world["ben"])
    assert status(world, b) == "received"


def test_void_reverses_an_entered_invoice(world):
    before = account_balance(world, "Vendor payables")
    b = through_entry(world, "Demo Electric LLC", "40.00")
    ap.void_bill(world["ledger"], b, why="Billed in error", by_party=world["ben"], today=DAY)
    assert status(world, b) == "voided"
    assert account_balance(world, "Vendor payables") == before


def test_funding_account_must_be_the_propertys_own_operating_account(world):
    other = q(
        world,
        "SELECT id FROM ledger.bank_account WHERE entity_id <> :p OR purpose <> 'operating' "
        "LIMIT 1",
        p=world["prop"],
    )
    for wrong in [x for x in (other, uuid.uuid4()) if x is not None]:
        with pytest.raises(ap.Refused, match="operating account of this property"):
            ap.set_origination(
                world["ledger"], property_id=world["prop"], rail="ach", funding_account_id=wrong
            )


def test_network_rail_pays_enrolled_vendors_by_ach_and_others_by_check(world):
    ap.set_origination(
        world["ledger"],
        property_id=world["prop"],
        rail="network",
        funding_account_id=world["funding"],
        network_customer_ref="DEMO-001",
    )
    try:
        ap.set_terms(
            world["ledger"],
            world["vendors"]["Demo Heating & Cooling"],
            net_days=15,
            network_enrolled=True,
        )
        hvac = through_entry(world, "Demo Heating & Cooling", "210.00")
        elec = through_entry(world, "Demo Electric LLC", "110.00")
        run = ap.request_payment(
            world["ledger"],
            property_id=world["prop"],
            pay_on=DAY + timedelta(30),
            by_party=world["ada"],
            now=NOW,
        )
        ap.approve_payment(world["ledger"], run, by_party=world["ben"], now=NOW)
        issued = ap.issue_payment(world["ledger"], run, by_party=world["ben"], now=NOW)
        assert issued.file_body is None
        methods = dict(
            world["ledger"]
            .connect()
            .execute(
                text(
                    "SELECT p.organization_name, pay.method FROM payables.payment pay "
                    "JOIN service.vendor v ON v.id = pay.vendor_id JOIN identity.party p "
                    "ON p.id = v.party_id WHERE pay.run_id = :r"
                ),
                {"r": run},
            )
            .all()
        )
        assert methods["Demo Heating & Cooling"] == "ach"
        assert methods["Demo Electric LLC"] == "check"
        assert status(world, hvac) == "issued" and status(world, elec) == "issued"
        ap.mark_paid(world["ledger"], run, on=DAY + timedelta(31))
        assert status(world, elec) == "paid"
    finally:
        ap.set_origination(
            world["ledger"],
            property_id=world["prop"],
            rail="ach",
            funding_account_id=world["funding"],
            odfi_routing=ODFI,
            odfi_name="Demonstration Bank",
            company_id="1234567890",
            company_name="KINGSBROOK EST",
        )


def test_a_returned_payment_reopens_its_invoices_and_retires_a_closed_account(world):
    ready_bank(world, "Demo Plumbing Co.", account="44443333")
    b = through_entry(world, "Demo Plumbing Co.", "500.00")
    later = NOW + timedelta(hours=80)
    run = ap.request_payment(
        world["ledger"],
        property_id=world["prop"],
        pay_on=DAY + timedelta(30),
        by_party=world["ada"],
        now=later,
    )
    ap.approve_payment(world["ledger"], run, by_party=world["ben"], now=later)
    ap.issue_payment(world["ledger"], run, by_party=world["ben"], now=later)
    ap.mark_paid(world["ledger"], run, on=DAY + timedelta(25))
    pay = q(world, "SELECT id FROM payables.payment WHERE run_id = :r", r=run)
    payables_before = account_balance(world, "Vendor payables")
    # A payment is returned only through its own payment request (QA 2026-12-09).
    with pytest.raises(ap.Refused, match="not part of this payment request"):
        ap.return_payment(
            world["ledger"], pay, code="R02", on=DAY + timedelta(27), run_id=uuid.uuid4()
        )
    ap.return_payment(world["ledger"], pay, code="R02", on=DAY + timedelta(27), run_id=run)
    assert status(world, b) == "entered"
    assert account_balance(world, "Vendor payables") - payables_before == Decimal("-500.00")
    assert (
        q(
            world,
            "SELECT count(*) FROM payables.vendor_bank WHERE vendor_id = :v AND retired_at IS NULL",
            v=world["vendors"]["Demo Plumbing Co."],
        )
        == 0
    )
    with world["ledger"].connect() as c:
        groups = {
            g["vendor_name"]: g
            for g in ap.candidates(c, world["prop"], DAY + timedelta(30), "ach", later)
        }
    assert groups["Demo Plumbing Co."]["stop"] == "No bank account on file"


def test_cancelling_a_request_puts_invoices_back_at_entry(world):
    ap.set_terms(
        world["ledger"],
        world["vendors"]["Demo Heating & Cooling"],
        net_days=30,
        network_enrolled=False,
    )
    ready_bank(world, "Demo Heating & Cooling", account="11112222")
    b = through_entry(world, "Demo Heating & Cooling", "33.00")
    later = NOW + timedelta(hours=90)
    run = ap.request_payment(
        world["ledger"],
        property_id=world["prop"],
        pay_on=DAY + timedelta(30),
        by_party=world["ada"],
        now=later,
    )
    assert status(world, b) == "requested"
    ap.cancel_run(world["ledger"], run, why="Wrong pay date", by_party=world["ada"])
    assert status(world, b) == "entered"


# Treasury timing (decision 0067) -------------------------------------------------------------


def test_a_worthwhile_discount_is_taken_on_its_day_and_posted_and_a_return_reverses_it(world):
    electric = world["vendors"]["Demo Electric LLC"]
    ap.set_terms(
        world["ledger"],
        electric,
        net_days=30,
        network_enrolled=False,
        discount_pct=Decimal("2"),
        discount_days=10,
    )
    with pytest.raises(ap.Refused, match="inside the terms"):
        ap.set_terms(
            world["ledger"],
            electric,
            net_days=10,
            network_enrolled=False,
            discount_pct=Decimal("2"),
            discount_days=10,
        )
    ready_bank(world, "Demo Electric LLC", account="55556666")
    b = through_entry(world, "Demo Electric LLC", "1000.00", principal=True)
    later = NOW + timedelta(hours=73)
    with world["ledger"].connect() as c:
        pl = ap.plan_for(c, ap.bill(c, b), later.date())
        # 2/10 net 30 is worth about 37% a year; the test property's cash earns nothing.
        assert pl.pay_on == date(2026, 12, 18) and pl.discount == Decimal("20.00")
        assert "Take the 2" in pl.reason and pl.method == "ach"
        # A day before the discount date the invoice is not yet due to be paid.
        early = ap.candidates(c, world["prop"], date(2026, 12, 17), "ach", later)
        assert all(x["id"] != b for g in early for x in g["bills"])
        cal = ap.calendar(c, world["prop"], later.date())
        assert any(d["on"] == date(2026, 12, 18) and d["discount"] >= 20 for d in cal)
    run = ap.request_payment(
        world["ledger"],
        property_id=world["prop"],
        pay_on=date(2026, 12, 18),
        by_party=world["ada"],
        now=later,
    )
    pay = q(
        world,
        "SELECT id FROM payables.payment WHERE run_id = :r AND vendor_id = :v",
        r=run,
        v=electric,
    )
    # Only this invoice earns its discount; anything else of the vendor's due by then rides
    # along at full amount.
    assert q(
        world, "SELECT discount FROM payables.payment_bill WHERE bill_id = :b", b=b
    ) == Decimal("20.00")
    gross = q(world, "SELECT sum(amount) FROM payables.payment_bill WHERE payment_id = :p", p=pay)
    net = q(world, "SELECT amount FROM payables.payment WHERE id = :p", p=pay)
    assert net == gross - Decimal("20.00")
    ap.approve_payment(world["ledger"], run, by_party=world["ben"], now=later)
    payables = account_balance(world, "Vendor payables")
    discounts = account_balance(world, "Purchase discounts")
    issued = ap.issue_payment(world["ledger"], run, by_party=world["cyd"], now=later)
    assert f"{int(net * 100):010d}" in issued.file_body
    assert account_balance(world, "Vendor payables") - payables == gross
    assert account_balance(world, "Purchase discounts") - discounts == Decimal("-20.00")
    remit = q(
        world,
        "SELECT m.body FROM payables.notice n JOIN comms.message m ON m.id = n.message_id "
        "WHERE n.kind = 'remittance' AND n.payment_id = :p",
        p=pay,
    )
    assert "less the early-pay discount of $20.00" in remit
    with world["ledger"].connect() as c:
        assert ap.measures(c, [world["prop"]], DAY)["discounts_taken"] >= Decimal("20.00")
    # The bank sends it back: the invoice is owed whole again and the discount is undone.
    ap.return_payment(world["ledger"], pay, code="R01", on=date(2026, 12, 21))
    assert account_balance(world, "Vendor payables") == payables
    assert account_balance(world, "Purchase discounts") == discounts
    assert status(world, b) == "entered"


def test_vendor_bank_and_payment_rows_follow_the_callers_scope(world):
    """QA M6 (decision 0077): the application role sees payables rows only where it sees the
    vendor or the payment request, and the vault's bank lookup answers only for those."""
    bid = ready_bank(world, account="000555666777")
    token = q(world, "SELECT token FROM payables.vendor_bank WHERE id = :b", b=bid)
    tables = ("vendor_terms", "vendor_bank", "notice", "payment", "payment_bill", "bill_line")
    # Nobody signed in: the application role sees none of it.
    with world["ledger"].begin() as c:
        c.execute(text("SET LOCAL ROLE upp_app"))
        for t in tables:
            assert c.execute(text(f"SELECT count(*) FROM payables.{t}")).scalar() == 0, t
        assert c.execute(text("SELECT * FROM vault.bank_facts(:t)"), {"t": token}).first() is None
    # The ledger writer, which posts for every property, keeps its reach.
    with world["ledger"].begin() as c:
        c.execute(text("SET LOCAL ROLE upp_ledger_writer"))
        assert c.execute(text("SELECT count(*) FROM payables.vendor_bank")).scalar() >= 1
        assert c.execute(text("SELECT last4 FROM vault.bank_facts(:t)"), {"t": token}).scalar() == (
            "6777"
        )


def test_a_years_insurance_is_a_prepaid_expensed_month_by_month(world):
    """ASC 340-10 (decision 0083): a service over more than one month is a prepaid expense."""
    _date = date
    b = invoice(world, "Demo Electric LLC", amount="1200.00")
    ap.approve_invoice(world["ledger"], b, by_party=world["ben"], is_principal=True, today=DAY)
    policy = ap.Line(
        "Insurance expense",
        Decimal("1200.00"),
        "Policy year 2027",
        service_from=_date(2027, 1, 1),
        service_to=_date(2027, 12, 31),
    )
    with pytest.raises(ap.Refused, match="not spread"):
        ap.enter_invoice(
            world["ledger"],
            b,
            lines=[
                ap.Line(
                    "Parts and supplies inventory",
                    Decimal("1200.00"),
                    None,
                    _date(2027, 1, 1),
                    _date(2027, 12, 31),
                )
            ],  # fmt: skip
            by_party=world["cyd"],
        )
    prepaid0 = account_balance(world, "Prepaid expenses")
    expense0 = account_balance(world, "Insurance expense")
    ap.enter_invoice(world["ledger"], b, lines=[policy], by_party=world["cyd"])
    assert account_balance(world, "Prepaid expenses") - prepaid0 == Decimal("1200.00")
    assert account_balance(world, "Insurance expense") == expense0
    months = ap.amortization_for(Decimal("1200.00"), ap_service(2027))
    assert len(months) == 12 and sum(a for _, a in months) == Decimal("1200.00")
    assert months[0][1] == Decimal("101.92")  # 31 of 365 days
    assert ap.amortize(world["ledger"], world["prop"], _date(2027, 3, 31)) == 3
    assert ap.amortize(world["ledger"], world["prop"], _date(2027, 3, 31)) == 0
    spent = sum((a for _, a in months[:3]), Decimal(0))
    assert account_balance(world, "Insurance expense") - expense0 == spent
    with pytest.raises(ap.Refused, match="credit memo"):
        ap.void_bill(world["ledger"], b, by_party=world["ben"], why="Wrong policy", today=DAY)


def ap_service(year):
    from psycopg.types.range import Range

    return Range(date(year, 1, 1), date(year + 1, 1, 1), "[)")


# Slop review defects (2026-12-12) ---------------------------------------------------------


def test_voiding_reverses_one_prepaid_line_not_every_line_of_the_same_amount(world):
    """Two equal lines on one account, one spread as a prepaid and one not: the void credits
    Prepaid expenses once and the expense once, as the entry debited them (C2)."""
    b = invoice(world, "Demo Electric LLC", amount="200.00")
    ap.approve_invoice(world["ledger"], b, by_party=world["ben"], is_principal=True, today=DAY)
    prepaid0 = account_balance(world, "Prepaid expenses")
    expense0 = account_balance(world, "Insurance expense")
    ap.enter_invoice(
        world["ledger"],
        b,
        lines=[
            ap.Line(
                "Insurance expense",
                Decimal("100.00"),
                "Policy year 2028",
                service_from=date(2028, 1, 1),
                service_to=date(2028, 12, 31),
            ),
            ap.Line("Insurance expense", Decimal("100.00"), "Endorsement fee"),
        ],  # fmt: skip
        by_party=world["cyd"],
    )
    assert account_balance(world, "Prepaid expenses") - prepaid0 == Decimal("100.00")
    assert account_balance(world, "Insurance expense") - expense0 == Decimal("100.00")
    ap.void_bill(world["ledger"], b, why="Billed twice", by_party=world["ben"], today=DAY)
    assert account_balance(world, "Prepaid expenses") == prepaid0
    assert account_balance(world, "Insurance expense") == expense0


def test_a_payment_is_dated_by_the_propertys_day_not_utc(world):
    """3 AM UTC on February 1 is still January 31 at a property in Michigan (C1)."""
    zone = q(world, "SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p",
             p=world["prop"])  # fmt: skip
    from zoneinfo import ZoneInfo

    moment = datetime(2027, 2, 1, 3, 0, tzinfo=UTC)
    with world["ledger"].connect() as c:
        local = ap._at_property(c, world["prop"], moment)
    assert local == moment.astimezone(ZoneInfo(zone)).replace(tzinfo=None)
    if zone.startswith("America/"):
        assert local.date() == date(2027, 1, 31)
