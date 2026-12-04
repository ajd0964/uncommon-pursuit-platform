"""Builds a small set of books through the accounting library, the way the platform will."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from python_accounting.models import Account, Currency, Entity, LineItem
from python_accounting.transactions import ClientInvoice, ClientReceipt


@dataclass
class Books:
    entity: Entity
    currency: Currency
    receivable: Account
    revenue: Account
    bank: Account


def open_books(s, name="Kingsbrook Estates") -> Books:
    entity = Entity(name=name)
    s.add(entity)
    s.commit()
    currency = Currency(name="US Dollars", code="USD", entity_id=entity.id)
    s.add(currency)
    s.commit()

    def account(label, kind):
        a = Account(name=label, account_type=kind, currency_id=currency.id, entity_id=entity.id)
        s.add(a)
        return a

    receivable = account("Resident receivables", Account.AccountType.RECEIVABLE)
    revenue = account("Lot rent", Account.AccountType.OPERATING_REVENUE)
    bank = account("Operating bank", Account.AccountType.BANK)
    s.commit()
    return Books(entity, currency, receivable, revenue, bank)


def post(s, kind, main, line_account, amount, when=None, narration="Lot rent"):
    t = kind(
        narration=narration,
        transaction_date=when or datetime.now(),
        account_id=main.id,
        entity_id=main.entity_id,
    )
    s.add(t)
    s.flush()
    li = LineItem(
        narration=narration,
        account_id=line_account.id,
        amount=Decimal(amount),
        entity_id=main.entity_id,
    )
    s.add(li)
    s.flush()
    t.line_items.add(li)
    s.flush()
    t.post(s)
    s.commit()
    return t


def rent_and_payment(s, books: Books):
    invoice = post(s, ClientInvoice, books.receivable, books.revenue, "650.00")
    receipt = post(s, ClientReceipt, books.receivable, books.bank, "400.00", narration="Payment")
    return invoice, receipt
