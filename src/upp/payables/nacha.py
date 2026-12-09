"""A Nacha ACH file of vendor credits (decision 0050).

The layout follows Nacha's ACH developer guide (achdevguide.nacha.org, "ACH File Details",
read 2026-12-08): 94-character records, blocking factor 10, a file header (1), one batch
header (5) per company and date, entry details (6) each followed by one CCD addenda (7, type
05) carrying the invoice numbers paid, a batch control (8) and a file control (9), the file
padded with records of nines to a whole block.

Vendor payments are Corporate Credit or Debit (CCD) credits: service class 220 (credits
only), transaction code 22 to a checking account and 32 to a savings account. Entry hash is
the sum of the receiving banks' eight-digit routing numbers, keeping the rightmost ten digits.

The file is built in memory and never stored, since it carries account numbers; the caller
keeps its SHA-256.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

RECORD = 94
BLOCK = 10
ENTRY_DESCRIPTION = "VENDOR PMT"


class FileRefused(ValueError):
    """The file cannot be built as asked; the message says why."""


def routing_ok(routing: str) -> bool:
    """The ABA routing number check digit: weights 3, 7, 1 repeating, sum divisible by 10."""
    if len(routing) != 9 or not routing.isdigit():
        return False
    weights = (3, 7, 1) * 3
    return sum(int(d) * w for d, w in zip(routing, weights, strict=True)) % 10 == 0


@dataclass(frozen=True)
class Origin:
    odfi_routing: str
    odfi_name: str
    company_id: str
    company_name: str


@dataclass(frozen=True)
class Credit:
    routing: str
    account: str
    account_type: str  # checking | savings
    amount: Decimal
    name: str
    vendor_ref: str
    remittance: str


def _alnum(value: str, width: int) -> str:
    """Upper case, printable ASCII only, left justified and space filled."""
    clean = "".join(ch for ch in (value or "").upper() if 32 <= ord(ch) < 127)
    return clean[:width].ljust(width)


def _num(value: int, width: int) -> str:
    s = str(value)
    if len(s) > width:
        raise FileRefused("A figure is too large for its field in the file.")
    return s.rjust(width, "0")


def _cents(amount: Decimal) -> int:
    cents = amount * 100
    if cents != cents.to_integral_value() or cents <= 0:
        raise FileRefused("Every payment is a positive amount in whole cents.")
    return int(cents)


def build(
    origin: Origin,
    credits: list[Credit],
    *,
    effective: date,
    created: datetime,
    file_id_modifier: str = "A",
) -> tuple[str, list[str]]:
    """The file's text and each credit's trace number, in the order given."""
    if not credits:
        raise FileRefused("A file needs at least one payment.")
    if not routing_ok(origin.odfi_routing):
        raise FileRefused("The originating bank's routing number is not right.")
    if len(origin.company_id) != 10:
        raise FileRefused("The company identification is ten characters.")
    for c in credits:
        if not routing_ok(c.routing):
            raise FileRefused(f"The routing number for {c.name} is not right.")
        if not c.account.isdigit() or not 4 <= len(c.account) <= 17:
            raise FileRefused(f"The account number for {c.name} is not right.")
        if c.account_type not in ("checking", "savings"):
            raise FileRefused("An account is checking or savings.")

    odfi8 = origin.odfi_routing[:8]
    lines: list[str] = []
    lines.append(
        "1"
        + "01"
        + " "
        + origin.odfi_routing
        + " "
        + origin.odfi_routing
        + created.strftime("%y%m%d")
        + created.strftime("%H%M")
        + _alnum(file_id_modifier, 1)
        + "094"
        + "10"
        + "1"
        + _alnum(origin.odfi_name, 23)
        + _alnum(origin.company_name, 23)
        + " " * 8
    )
    lines.append(
        "5"
        + "220"
        + _alnum(origin.company_name, 16)
        + " " * 20
        + _alnum(origin.company_id, 10)
        + "CCD"
        + _alnum(ENTRY_DESCRIPTION, 10)
        + " " * 6
        + effective.strftime("%y%m%d")
        + "   "
        + "1"
        + odfi8
        + _num(1, 7)
    )
    traces: list[str] = []
    entry_hash = 0
    total = 0
    for seq, c in enumerate(credits, start=1):
        trace = odfi8 + _num(seq, 7)
        traces.append(trace)
        cents = _cents(c.amount)
        total += cents
        entry_hash += int(c.routing[:8])
        lines.append(
            "6"
            + ("22" if c.account_type == "checking" else "32")
            + c.routing[:8]
            + c.routing[8]
            + _alnum(c.account, 17)
            + _num(cents, 10)
            + _alnum(c.vendor_ref, 15)
            + _alnum(c.name, 22)
            + "  "
            + "1"
            + trace
        )
        lines.append("7" + "05" + _alnum(c.remittance, 80) + _num(1, 4) + trace[-7:])
    hash10 = int(str(entry_hash)[-10:])
    count = len(credits) * 2
    lines.append(
        "8"
        + "220"
        + _num(count, 6)
        + _num(hash10, 10)
        + _num(0, 12)
        + _num(total, 12)
        + _alnum(origin.company_id, 10)
        + " " * 19
        + " " * 6
        + odfi8
        + _num(1, 7)
    )
    records = len(lines) + 1
    blocks = math.ceil(records / BLOCK)
    lines.append(
        "9"
        + _num(1, 6)
        + _num(blocks, 6)
        + _num(count, 8)
        + _num(hash10, 10)
        + _num(0, 12)
        + _num(total, 12)
        + " " * 39
    )
    lines.extend("9" * RECORD for _ in range(blocks * BLOCK - records))
    for line in lines:
        assert len(line) == RECORD, line
    return "\n".join(lines) + "\n", traces


def sha256(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def remittance_line(numbers: list[str]) -> str:
    """The invoice numbers a payment covers, as far as 80 characters allow; the remittance
    advice sent to the vendor carries the full list."""
    text = "INV " + " ".join(numbers)
    if len(text) <= 80:
        return text
    cut = text[:72].rsplit(" ", 1)[0]
    return cut + " AND MORE"


# Household debits (decision 0053) ------------------------------------------------------------
#
# Rent drawn from a household's own account. A debit the household set up online is WEB; one
# set up on a signed paper form is PPD. Service class 225 (debits only); transaction code 27
# from a checking account, 37 from a savings account. A WEB entry carries its payment type in
# the discretionary data field: R for a recurring payment (autopay), S for a single one. No
# addenda record is sent.


@dataclass(frozen=True)
class Debit:
    routing: str
    account: str
    account_type: str  # checking | savings
    amount: Decimal
    name: str
    individual_id: str
    recurring: bool


def build_debits(
    origin: Origin,
    debits: list[Debit],
    *,
    sec: str,
    description: str,
    effective: date,
    created: datetime,
    file_id_modifier: str = "A",
) -> tuple[str, list[str]]:
    """The file's text and each debit's trace number, in the order given."""
    if sec not in ("WEB", "PPD"):
        raise FileRefused("A household debit is WEB (set up online) or PPD (set up on paper).")
    if not debits:
        raise FileRefused("A file needs at least one payment.")
    if not routing_ok(origin.odfi_routing):
        raise FileRefused("The originating bank's routing number is not right.")
    if len(origin.company_id) != 10:
        raise FileRefused("The company identification is ten characters.")
    for x in debits:
        if not routing_ok(x.routing):
            raise FileRefused(f"The routing number for {x.name} is not right.")
        if not x.account.isdigit() or not 4 <= len(x.account) <= 17:
            raise FileRefused(f"The account number for {x.name} is not right.")
        if x.account_type not in ("checking", "savings"):
            raise FileRefused("An account is checking or savings.")
    odfi8 = origin.odfi_routing[:8]
    lines = [
        "1"
        + "01"
        + " "
        + origin.odfi_routing
        + " "
        + origin.odfi_routing
        + created.strftime("%y%m%d")
        + created.strftime("%H%M")
        + _alnum(file_id_modifier, 1)
        + "094"
        + "10"
        + "1"
        + _alnum(origin.odfi_name, 23)
        + _alnum(origin.company_name, 23)
        + " " * 8,
        "5"
        + "225"
        + _alnum(origin.company_name, 16)
        + " " * 20
        + _alnum(origin.company_id, 10)
        + sec
        + _alnum(description, 10)
        + " " * 6
        + effective.strftime("%y%m%d")
        + "   "
        + "1"
        + odfi8
        + _num(1, 7),
    ]
    traces: list[str] = []
    entry_hash = 0
    total = 0
    for seq, x in enumerate(debits, start=1):
        trace = odfi8 + _num(seq, 7)
        traces.append(trace)
        cents = _cents(x.amount)
        total += cents
        entry_hash += int(x.routing[:8])
        payment_type = ("R " if x.recurring else "S ") if sec == "WEB" else "  "
        lines.append(
            "6"
            + ("27" if x.account_type == "checking" else "37")
            + x.routing[:8]
            + x.routing[8]
            + _alnum(x.account, 17)
            + _num(cents, 10)
            + _alnum(x.individual_id, 15)
            + _alnum(x.name, 22)
            + payment_type
            + "0"
            + trace
        )
    hash10 = int(str(entry_hash)[-10:])
    count = len(debits)
    lines.append(
        "8"
        + "225"
        + _num(count, 6)
        + _num(hash10, 10)
        + _num(total, 12)
        + _num(0, 12)
        + _alnum(origin.company_id, 10)
        + " " * 19
        + " " * 6
        + odfi8
        + _num(1, 7)
    )
    records = len(lines) + 1
    blocks = math.ceil(records / BLOCK)
    lines.append(
        "9"
        + _num(1, 6)
        + _num(blocks, 6)
        + _num(count, 8)
        + _num(hash10, 10)
        + _num(total, 12)
        + _num(0, 12)
        + " " * 39
    )
    lines.extend("9" * RECORD for _ in range(blocks * BLOCK - records))
    for line in lines:
        assert len(line) == RECORD, line
    return "\n".join(lines) + "\n", traces
