"""Opening an entity's books and posting with context, on top of the forked library."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from python_accounting.models import Account, Currency, LineItem
from python_accounting.models import Entity as LedgerEntity
from sqlalchemy import text

# The starting chart each entity inherits. Codes are assigned by the library.
STANDARD_CHART: dict[str, Account.AccountType] = {
    "Operating bank": Account.AccountType.BANK,
    "Trust bank": Account.AccountType.BANK,
    "Resident receivables": Account.AccountType.RECEIVABLE,
    "Guest ledger": Account.AccountType.RECEIVABLE,
    "City ledger": Account.AccountType.RECEIVABLE,
    "Tenant receivables": Account.AccountType.RECEIVABLE,
    "Vendor payables": Account.AccountType.PAYABLE,
    "Security deposits held": Account.AccountType.CURRENT_LIABILITY,
    "Lot rent": Account.AccountType.OPERATING_REVENUE,
    "Late fees": Account.AccountType.OPERATING_REVENUE,
    "Damage recoveries": Account.AccountType.OPERATING_REVENUE,
    "Rooms revenue": Account.AccountType.OPERATING_REVENUE,
    "Food and beverage revenue": Account.AccountType.OPERATING_REVENUE,
    "CAM recoveries": Account.AccountType.OPERATING_REVENUE,
    "Common area expense": Account.AccountType.OPERATING_EXPENSE,
    "Bank service charges": Account.AccountType.OPERATING_EXPENSE,
    "Due from affiliates": Account.AccountType.CURRENT_ASSET,
    "Due to affiliates": Account.AccountType.CURRENT_LIABILITY,
    "Owner distributions": Account.AccountType.EQUITY,
    "Owner equity": Account.AccountType.EQUITY,
    "Investment income": Account.AccountType.NON_OPERATING_REVENUE,
    # Parts and supplies (decision 0046).
    "Parts and supplies inventory": Account.AccountType.INVENTORY,
    "Repairs and maintenance": Account.AccountType.OPERATING_EXPENSE,
    "Inventory adjustments": Account.AccountType.OPERATING_EXPENSE,
    # Accounts payable and vendor payments (decision 0050): where a bill is coded, and the
    # money between release of a payment run and the bank's debit.
    "Vendor payments in transit": Account.AccountType.CURRENT_LIABILITY,
    "Utilities": Account.AccountType.OPERATING_EXPENSE,
    "Landscaping and grounds": Account.AccountType.OPERATING_EXPENSE,
    "Contract services": Account.AccountType.OPERATING_EXPENSE,
    "Professional fees": Account.AccountType.OPERATING_EXPENSE,
    "Insurance expense": Account.AccountType.OPERATING_EXPENSE,
    "Office and administrative": Account.AccountType.OPERATING_EXPENSE,
    "Capital improvements": Account.AccountType.NON_CURRENT_ASSET,
    # Purchase orders (decision 0049): goods received before the vendor's invoice. A matched
    # invoice is credited to Vendor payables, the one payables control account.
    "Received not invoiced": Account.AccountType.CURRENT_LIABILITY,
    # Foreign currency (decision 0068): restatement of foreign-currency monetary accounts at
    # the closing rate (ASC 830-20-35-2). A credit balance is a gain, a debit a loss.
    "Foreign exchange gain or loss": Account.AccountType.NON_OPERATING_REVENUE,
    # Treasury timing (decision 0067): early-pay discounts taken, kept below NOI; and any late
    # fee, interest or finance charge a vendor bills, coded where it shows (target: none).
    "Purchase discounts": Account.AccountType.NON_OPERATING_REVENUE,
    # Renamed by decision 0083 so it is never mistaken for residents' "Late fees" revenue.
    "Vendor late charges and interest": Account.AccountType.OTHER_EXPENSE,
    # Rent for every asset class (decision 0076): apartments and rental homes, commercial
    # suites, and seasonal stays, beside lot rent and rooms revenue above.
    "Residential rent": Account.AccountType.OPERATING_REVENUE,
    "Commercial base rent": Account.AccountType.OPERATING_REVENUE,
    "Seasonal rent": Account.AccountType.OPERATING_REVENUE,
    # Assets and expenses in their periods (decision 0083; ASC 360, ASC 340). Land is never
    # depreciated; the rest of the register is, straight-line, into one contra account.
    "Land": Account.AccountType.NON_CURRENT_ASSET,
    "Buildings and improvements": Account.AccountType.NON_CURRENT_ASSET,
    "Furniture, fixtures and equipment": Account.AccountType.NON_CURRENT_ASSET,
    "Accumulated depreciation": Account.AccountType.CONTRA_ASSET,
    "Depreciation expense": Account.AccountType.OPERATING_EXPENSE,
    "Impairment loss": Account.AccountType.OPERATING_EXPENSE,
    "Gain or loss on disposal of assets": Account.AccountType.NON_OPERATING_REVENUE,
    "Prepaid expenses": Account.AccountType.CURRENT_ASSET,
    "Accrued expenses": Account.AccountType.CURRENT_LIABILITY,
    # A count of stock bought and expensed before the platform's books: the correction of
    # earlier periods' expense, kept apart from owners' contributions (ASC 250-10-45-23).
    "Retained earnings adjustments": Account.AccountType.EQUITY,
    # Collectibility and credit losses (decision 0084). Lease income not probable of
    # collection is taken back from lease income into its own allowance (ASC 842-30-25-13);
    # other receivables carry an allowance for expected credit losses (ASC 326-20). Both
    # allowances sit against receivables in current assets.
    "Allowance for uncollectible lease income": Account.AccountType.CONTRA_ASSET,
    "Allowance for credit losses": Account.AccountType.CONTRA_ASSET,
    "Credit loss expense": Account.AccountType.OPERATING_EXPENSE,
}

# Contra accounts that net against receivables, so the balance sheet shows them in current
# assets beside what they reduce (decision 0084).
RECEIVABLE_ALLOWANCES = (
    "allowance for uncollectible lease income",
    "allowance for credit losses",
)

# Excluded from net operating income, a real estate measure that is before depreciation and
# impairment; both stay operating expenses in the GAAP income statement (decision 0083).
NOI_EXCLUDED = ("depreciation expense", "impairment loss")


@dataclass
class Books:
    entity_id: uuid.UUID
    ledger_entity: LedgerEntity
    currency: Currency
    accounts: dict[str, Account] = field(default_factory=dict)

    def __getitem__(self, name: str) -> Account:
        return self.accounts[name]


def open_books(s, entity_id: uuid.UUID, name: str) -> Books:
    """Create the library entity, its currency and the standard chart, and link the books
    to the platform entity (one set of books per entity, enforced by ledger.entity_book)."""
    le = LedgerEntity(name=name)
    s.add(le)
    s.flush()
    # The library's ORM listeners do not accept textual SQL, so go to the connection.
    s.connection().execute(
        text("INSERT INTO ledger.entity_book (entity_id, ledger_entity_id) VALUES (:e, :l)"),
        {"e": entity_id, "l": le.id},
    )
    currency = Currency(name="US Dollars", code="USD", entity_id=le.id)
    s.add(currency)
    s.flush()
    books = Books(entity_id, le, currency)
    for label, kind in STANDARD_CHART.items():
        a = Account(name=label, account_type=kind, currency_id=currency.id, entity_id=le.id)
        s.add(a)
        books.accounts[label] = a
    s.flush()
    return books


def use_books(s, entity_id: uuid.UUID) -> Books:
    """Scope a fresh accounting session to an entity's existing books and load its chart."""
    ledger_entity_id = (
        s.connection()
        .execute(
            text("SELECT ledger_entity_id FROM ledger.entity_book WHERE entity_id = :e"),
            {"e": entity_id},
        )
        .scalar_one()
    )
    le = s.get(LedgerEntity, ledger_entity_id, execution_options={"ignore_isolation": True})
    s.entity = le
    by_name = {a.name.lower(): a for a in s.query(Account).filter(Account.entity_id == le.id).all()}
    currency = s.query(Currency).filter(Currency.entity_id == le.id).first()
    books = Books(entity_id, le, currency)
    # Every account of the entity, under its own name: the standard chart and any account a
    # conversion added (a converted lease's charge may post to one).
    for account in by_name.values():
        books.accounts[account.name] = account
    for label in STANDARD_CHART:
        if label.lower() in by_name:
            books.accounts[label] = by_name[label.lower()]
    return books


def ensure_account(s, books: Books, label: str) -> Account:
    """The account of the standard chart under `label`, opened now for books that were
    opened before it joined the chart."""
    if label in books.accounts:
        return books.accounts[label]
    a = Account(
        name=label,
        account_type=STANDARD_CHART[label],
        currency_id=books.currency.id,
        entity_id=books.ledger_entity.id,
    )
    s.add(a)
    s.flush()
    books.accounts[label] = a
    return a


def ensure_reporting_period(s, ledger_entity_id: int, when: datetime) -> None:
    """Open the entity's reporting period for the calendar year of `when` if it has none,
    so a posting dated in a new year does not fail. Closing a period remains a deliberate
    act, enforced in the database (decision 0002)."""
    from python_accounting.models import ReportingPeriod

    year = ReportingPeriod.date_year(when, s.entity)
    exists = (
        s.query(ReportingPeriod)
        .filter(
            ReportingPeriod.entity_id == ledger_entity_id,
            ReportingPeriod.calendar_year == year,
        )
        .first()
    )
    if exists is None:
        count = (
            s.query(ReportingPeriod).filter(ReportingPeriod.entity_id == ledger_entity_id).count()
        )
        s.add(
            ReportingPeriod(calendar_year=year, period_count=count + 1, entity_id=ledger_entity_id)
        )
        s.flush()


def local_now(s, ledger_entity_id: int) -> datetime:
    """The entity's local wall-clock time, naive (as the ledger stores dates): its
    property's time zone where it has one, else the server's clock."""
    zone = (
        s.connection()
        .execute(
            text(
                "SELECT p.time_zone FROM ledger.entity_book b "
                "JOIN inventory.property_profile p ON p.entity_id = b.entity_id "
                "WHERE b.ledger_entity_id = :l"
            ),
            {"l": ledger_entity_id},
        )
        .scalar()
    )
    if not zone:
        return datetime.now()
    return datetime.now(ZoneInfo(zone)).replace(tzinfo=None)


def open_date(s, entity_id: uuid.UUID, wanted: datetime) -> datetime:
    """`wanted` if its month is open; otherwise now, so a scheduled posting (a month's
    depreciation, a prepaid month) for a month already closed lands in the current period
    rather than being refused or reopening the month (decision 0083)."""
    state = (
        s.connection()
        .execute(
            text("SELECT close.month_state(:e, CAST(:d AS date))"),
            {"e": entity_id, "d": wanted.date()},
        )
        .scalar()
    )
    if state in (None, "open"):
        return wanted
    now = datetime.now().replace(microsecond=0)
    return max(now, wanted)


def draft(
    s,
    kind,
    main: Account,
    lines: list[tuple[Account, Decimal | str]],
    *,
    narration: str,
    when: datetime | None = None,
    credited: bool | None = None,
):
    """Build a library transaction with its line items, flushed but not posted. Without a
    `when`, the posting is dated by the entity's own wall clock, so an evening posting at an
    Eastern community lands on its local day, not the server's UTC date."""
    extra = {} if credited is None else {"credited": credited}
    when = when or local_now(s, main.entity_id)
    ensure_reporting_period(s, main.entity_id, when)
    t = kind(
        narration=narration,
        transaction_date=when,
        account_id=main.id,
        entity_id=main.entity_id,
        **extra,
    )
    s.add(t)
    s.flush()
    for account, amount in lines:
        li = LineItem(
            narration=narration,
            account_id=account.id,
            amount=Decimal(amount),
            entity_id=main.entity_id,
        )
        s.add(li)
        s.flush()
        t.line_items.add(li)
    s.flush()
    return t


def record_context(
    s,
    transaction_id: int,
    subledger: str,
    *,
    property_id: uuid.UUID | None = None,
    space_id: uuid.UUID | None = None,
    party_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    folio_window: str | None = None,
    counterpart_transaction_id: int | None = None,
) -> None:
    # The library's ORM listeners do not accept textual SQL, so go to the connection.
    s.connection().execute(
        text(
            "INSERT INTO ledger.posting_context (transaction_id, subledger, property_id, "
            "space_id, party_id, agreement_id, folio_window, counterpart_transaction_id) "
            "VALUES (:t, :sl, :pr, :sp, :pa, :ag, :fw, :cp)"
        ),
        {
            "t": transaction_id,
            "sl": subledger,
            "pr": property_id,
            "sp": space_id,
            "pa": party_id,
            "ag": agreement_id,
            "fw": folio_window,
            "cp": counterpart_transaction_id,
        },
    )


def post(
    s,
    kind,
    main: Account,
    lines: list[tuple[Account, Decimal | str]],
    *,
    narration: str,
    subledger: str,
    when: datetime | None = None,
    credited: bool | None = None,
    **context,
):
    """Post a library transaction and record its context in the same database transaction.
    The caller commits."""
    t = draft(s, kind, main, lines, narration=narration, when=when, credited=credited)
    record_context(s, t.id, subledger, **context)
    t.post(s)
    return t


def post_intercompany(
    s_from,
    s_to,
    *,
    from_main: Account,
    from_lines: list[tuple[Account, Decimal | str]],
    to_main: Account,
    to_lines: list[tuple[Account, Decimal | str]],
    narration: str,
    kind,
    from_credited: bool = True,
    to_credited: bool = False,
):
    """The two halves of an intercompany entry, each in its own entity's books, posted in
    the same database transaction and linked to each other. Both sessions must share one
    connection; the caller commits it, so both halves exist or neither does."""
    t_from = draft(s_from, kind, from_main, from_lines, narration=narration, credited=from_credited)
    t_to = draft(s_to, kind, to_main, to_lines, narration=narration, credited=to_credited)
    record_context(s_from, t_from.id, "intercompany", counterpart_transaction_id=t_to.id)
    record_context(s_to, t_to.id, "intercompany", counterpart_transaction_id=t_from.id)
    t_from.post(s_from)
    t_to.post(s_to)
    return t_from, t_to
