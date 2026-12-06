"""Converting a property from a Rent Manager month-end pull (Kingsbrook MVP+, decision 0010).

The pull is the set of read-only API responses saved on the operator's machine: units, unit
types, current leases, the aged receivables and the security deposit report as of the
month end, the recurring charges on the rent roll, charge types, the GL chart and the trial
balance. `load_pull` reads them into plain records, keeping no names, addresses, contact
details or dates of birth: residents enter the platform under a pseudonym built from Rent
Manager's display id. `convert` stands the property up and posts opening balances as of the
month end; `tie_out` files the same month end's figures and compares them with
`upp.parallel.compare`.

Where Rent Manager's own reports disagree with its general ledger (receivables, deposits),
the per-resident figures are posted to each lease and the remainder is posted once, with no
lease, and named in the conversion's known differences. Nothing is silently absorbed."""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

from python_accounting.database.session import get_session
from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.agreement import Charge, create_lot_lease
from upp.entity.models import EntityKind
from upp.entity.service import create_entity
from upp.identity.service import create_person, grant_role
from upp.ledger.books import draft, open_books, record_context, use_books
from upp.ledger.engine import unit_of_work
from upp.parallel import ExternalFigure, compare, file_run, map_gl_account, map_tenant

CENT = Decimal("0.01")
AT = Account.AccountType

# Rent Manager GL account types to the ledger library's.
RM_TYPES = {
    "Bank": AT.BANK,
    "Accounts Receivable": AT.RECEIVABLE,
    "Other Current Asset": AT.CURRENT_ASSET,
    "Fixed Asset": AT.NON_CURRENT_ASSET,
    "Other Asset": AT.NON_CURRENT_ASSET,
    "Accounts Payable": AT.PAYABLE,
    "Credit Card": AT.CURRENT_LIABILITY,
    "Other Current Liability": AT.CURRENT_LIABILITY,
    "Long Term Liability": AT.NON_CURRENT_LIABILITY,
    "Equity": AT.EQUITY,
    "Income": AT.OPERATING_REVENUE,
    "Non Operating Income": AT.NON_OPERATING_REVENUE,
    "Cost of Goods Sold": AT.DIRECT_EXPENSE,
    "Expense": AT.OPERATING_EXPENSE,
    "Non Controllable Expense": AT.OVERHEAD_EXPENSE,
    "Non Operating Expense": AT.OTHER_EXPENSE,
}

# Rent Manager accounts that are the platform's standard accounts (by GL reference).
STANDARD_FOR = {
    "110": "Resident receivables",
    "240": "Security deposits held",
    "200": "Vendor payables",
    "400.01": "Lot rent",
    "430.03": "Late fees",
    "470.20": "Damage recoveries",
    "798.04": "Bank service charges",
}
RECEIVABLE_REF, DEPOSIT_REF = "110", "240"
CLEARING = "Conversion clearing"

# Recurring charge types with a platform code of their own.
CHARGE_CODES = {"RC-L": "lot_rent", "RC-H": "home_rent"}


def _d(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT)


def _day(value: str | None) -> date | None:
    return datetime.fromisoformat(value[:10]).date() if value else None


@dataclass
class Lease:
    tenant_id: int
    display_id: int
    unit_id: int
    move_in: date
    charges: list[tuple[str, str, Decimal, str]] = field(default_factory=list)
    # (charge type name, description, monthly amount, GL reference)


@dataclass
class Pull:
    as_of: date
    property_name: str
    unit_types: dict[int, str]
    units: dict[int, tuple[str, int]]  # unit id -> (name, unit type id)
    leases: list[Lease]
    display_ids: dict[int, int]  # tenant id -> display id
    balances: dict[int, Decimal]  # tenant id -> receivable as of the month end
    deposits: dict[int, Decimal]  # tenant id -> deposit held as of the month end
    gl: list[dict]  # reference, name, type, amount (debit positive)
    skipped_charges: list[tuple[int, str, Decimal]]  # tenant, charge type, amount
    sources: dict[str, bytes]

    @property
    def gl_by_ref(self) -> dict[str, dict]:
        return {g["reference"]: g for g in self.gl}


def load_pull(folder: Path, as_of: date) -> Pull:
    """Read a saved pull. Names and contact details in the source files are never read
    into the result."""
    tag = as_of.isoformat()

    def j(name):
        return json.loads((folder / name).read_text())

    prop = j("properties.json")[0]
    unit_types = {u["UnitTypeID"]: u["Name"] for u in j("unittypes.json")}
    units = {u["UnitID"]: (u["Name"], u["UnitTypeID"]) for u in j("units_all.json")}
    aged = j(f"report78_AgedReceivables_{tag}.json")["Grid1"]
    deposits_report = j(f"report83_securitydeposit_{tag}.json")["Grid1"]
    rent_roll = j(f"report67_RentRoll_{tag}.json")["Grid1"]

    display: dict[int, int] = {}
    for r in rent_roll:
        display[r["CustomerID"]] = r["CustomerDisplayID"]
    for r in aged:
        display.setdefault(r["AccountsAccountID"], r["CustomersCustomerDisplayID"])
    for r in deposits_report:
        display.setdefault(r["AccountsAccountID"], r["CustomersCustomerDisplayID"])

    balances: dict[int, Decimal] = defaultdict(Decimal)
    for r in aged:
        balances[r["AccountsAccountID"]] += _d(r["TotalLeft"])
    deposits: dict[int, Decimal] = defaultdict(Decimal)
    for r in deposits_report:
        deposits[r["AccountsAccountID"]] += _d(r["Held"])

    charge_types = {c["ChargeTypeID"]: c for c in j("chargetypes.json")}
    gl_accounts = {g["GLAccountID"]: g for g in j("glaccounts_all.json")}
    recurring: dict[int, list] = defaultdict(list)
    skipped = []
    for r in rent_roll:
        for col, value in r.items():
            m = re.fullmatch(r"ct(\d+)", col)
            if not m or not value:
                continue
            ct = charge_types.get(int(m.group(1)))
            if ct is None:
                continue
            amount = _d(value)
            if amount <= 0:  # concessions: a schedule holds positive charges only
                skipped.append((r["CustomerID"], ct["Name"], amount))
                continue
            gla = gl_accounts.get(ct["GLAccountID"], {})
            recurring[r["CustomerID"]].append(
                (ct["Name"], gla.get("Name") or ct["Name"], amount, gla.get("Reference") or "")
            )

    leases = []
    for t in j("tenants_kb_current_leases.json"):
        lease = t["Leases"][0]
        leases.append(
            Lease(
                t["TenantID"],
                display.get(t["TenantID"], t["TenantID"]),
                lease["UnitID"],
                _day(lease["MoveInDate"]),
                recurring.get(t["TenantID"], []),
            )
        )

    gl = []
    for r in j(f"trialbalance_163_{tag}.json")["Grid1"]:
        ref, _, name = r["GLAccountName"].partition(" ")
        gl.append(
            {
                "reference": ref,
                "name": name.strip() or ref,
                "type": r["GLAccountTypeName"],
                "amount": _d(r["Debit"]) - _d(r["Credit"]),
            }
        )

    sources = {
        n: (folder / n).read_bytes()
        for n in (
            f"report78_AgedReceivables_{tag}.json",
            f"report83_securitydeposit_{tag}.json",
            f"trialbalance_163_{tag}.json",
        )
    }
    return Pull(
        as_of,
        prop["Name"],
        unit_types,
        units,
        leases,
        display,
        dict(balances),
        dict(deposits),
        gl,
        skipped,
        sources,
    )


def account_name(g: dict) -> str:
    return STANDARD_FOR.get(g["reference"]) or f"{g['reference']} {g['name']}"


@dataclass
class Conversion:
    property_id: uuid.UUID
    agreements: dict[int, uuid.UUID]  # tenant id -> agreement
    spaces: int
    residents: int
    current_leases: int
    former_residents: int
    charges: int
    postings: int
    known_differences: list[dict]


def _pseudonym(display_id: int) -> tuple[str, str]:
    return "Resident", f"KB-{display_id}"


def convert(
    plain: Engine,
    ledger: Engine,
    pull: Pull,
    *,
    shortcode: str = "KEP",
    jurisdiction: str = "US-MI",
    time_zone: str = "America/Detroit",
) -> Conversion:
    """Stand the property up from the pull and post opening balances as of its month end."""
    month_start = pull.as_of.replace(day=1)
    agreements: dict[int, uuid.UUID] = {}
    charges = 0
    with Session(plain) as s:
        prop = create_entity(
            s, shortcode=shortcode, legal_name=pull.property_name, kind=EntityKind.PROPERTY
        ).id
        s.execute(
            text(
                "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
                "address_line1, locality, region, postal_code, jurisdiction, time_zone) VALUES "
                "(:e, 'manufactured_housing', 'On file', 'On file', 'MI', 'On file', :j, :tz)"
            ),
            {"e": prop, "j": jurisdiction, "tz": time_zone},
        )
        categories = {}
        for type_id, name in pull.unit_types.items():
            categories[type_id] = s.execute(
                text(
                    "INSERT INTO inventory.space_category (property_id, code, name) "
                    "VALUES (:p, :c, :n) RETURNING id"
                ),
                {"p": prop, "c": f"UT-{type_id}", "n": name},
            ).scalar_one()
        spaces = {}
        for unit_id, (name, type_id) in pull.units.items():
            spaces[unit_id] = s.execute(
                text(
                    "INSERT INTO inventory.space (property_id, space_type, code, category_id, "
                    "occupancy_modes) VALUES (:p, 'lot', :c, :cat, '{lot_lease}') RETURNING id"
                ),
                {"p": prop, "c": name, "cat": categories[type_id]},
            ).scalar_one()

        def person(tenant_id: int, since: date) -> uuid.UUID:
            given, family = _pseudonym(pull.display_ids.get(tenant_id, tenant_id))
            p = create_person(s, given, family, registered_at=prop)
            grant_role(s, p, "resident", prop, start=datetime.combine(since, time(), tzinfo=UTC))
            return p

        for lease in pull.leases:
            party = person(lease.tenant_id, lease.move_in)
            schedule = []
            for ct_name, desc, amount, ref in lease.charges:
                code = CHARGE_CODES.get(ct_name) or re.sub(r"[^a-z0-9]+", "_", ct_name.lower())
                if not code[0].isalpha():
                    code = f"c_{code}"
                gl = pull.gl_by_ref.get(ref)
                ledger_account = account_name(gl) if gl else desc
                schedule.append(Charge(code, desc, amount, ledger_account))
            charges += len(schedule)
            agreements[lease.tenant_id] = create_lot_lease(
                s,
                property_id=prop,
                issuing_entity_id=prop,
                reference=f"KB-{lease.display_id}",
                lot_id=spaces[lease.unit_id],
                lessees=[party],
                starts_on=lease.move_in,
                ends_on=None,
                charges=schedule,
            )
        # Former residents who still owe, or are owed, as of the month end: a record to
        # carry the balance, with no lot held.
        former = [t for t in sorted(pull.balances) if t not in agreements and pull.balances[t] != 0]
        for tenant_id in former:
            party = person(tenant_id, month_start)
            a = s.execute(
                text(
                    "INSERT INTO agreement.agreement (type, issuing_entity_id, property_id, "
                    "jurisdiction, reference) VALUES ('lot_lease', :e, :e, :j, :r) RETURNING id"
                ),
                {"e": prop, "j": jurisdiction, "r": f"KB-F-{pull.display_ids[tenant_id]}"},
            ).scalar_one()
            s.execute(
                text(
                    "INSERT INTO agreement.agreement_party (agreement_id, party_id, role, valid) "
                    "VALUES (:a, :p, 'lessee', daterange(:d, NULL))"
                ),
                {"a": a, "p": party, "d": month_start},
            )
            agreements[tenant_id] = a
        s.commit()

    # Books: the standard chart plus every Rent Manager account it lacks.
    ls = get_session(ledger)
    books = open_books(ls, prop, pull.property_name)
    existing = {n.lower() for n in books.accounts}
    for g in pull.gl:
        name = account_name(g)
        if name.lower() not in existing:
            ls.add(
                Account(
                    name=name,
                    account_type=RM_TYPES[g["type"]],
                    currency_id=books.currency.id,
                    entity_id=books.ledger_entity.id,
                )
            )
            existing.add(name.lower())
    ls.add(
        Account(
            name=CLEARING,
            account_type=AT.EQUITY,
            currency_id=books.currency.id,
            entity_id=books.ledger_entity.id,
        )
    )
    ls.commit()
    ls.close()

    when = datetime.combine(pull.as_of, time(12))
    postings = 0
    known = []
    with unit_of_work(ledger) as s:
        books = use_books(s, prop)
        by_name = {
            a.name.lower(): a
            for a in s.query(Account).filter(Account.entity_id == books.ledger_entity.id).all()
        }

        def post(acct_name, amount, narration, subledger, agreement=None):
            nonlocal postings
            if amount == 0:
                return
            t = draft(
                s,
                JournalEntry,
                by_name[CLEARING.lower()],
                [(by_name[acct_name.lower()], abs(amount))],
                narration=narration,
                when=when,
                credited=amount > 0,  # clearing credited when the account is debited
            )
            record_context(s, t.id, subledger, property_id=prop, agreement_id=agreement)
            t.post(s)
            postings += 1

        for tenant_id, amount in sorted(pull.balances.items()):
            post(
                "Resident receivables",
                amount,
                "Opening balance from Rent Manager",
                "receivables",
                agreements.get(tenant_id),
            )
        unplaced_deposits = Decimal(0)
        for tenant_id, amount in sorted(pull.deposits.items()):
            if tenant_id not in agreements:
                unplaced_deposits += amount
                continue
            post(
                "Security deposits held",
                -amount,
                "Security deposit held, from Rent Manager",
                "security_deposits",
                agreements[tenant_id],
            )
        gl = pull.gl_by_ref
        ar_rest = gl[RECEIVABLE_REF]["amount"] - sum(pull.balances.values(), Decimal(0))
        dep_rest = -gl[DEPOSIT_REF]["amount"] - (sum(pull.deposits.values(), Decimal(0)))
        dep_rest += unplaced_deposits
        if ar_rest:
            post("Resident receivables", ar_rest, "GL receivable not on any resident", "general")
            known.append(
                {
                    "item": "Receivables in the GL beyond the aged receivables report",
                    "amount": ar_rest,
                }
            )
        if dep_rest:
            post("Security deposits held", -dep_rest, "GL deposits not on any resident", "general")
            known.append(
                {
                    "item": "Deposits in the GL beyond the security deposit report",
                    "amount": dep_rest,
                }
            )
        for g in pull.gl:
            if g["reference"] in (RECEIVABLE_REF, DEPOSIT_REF):
                continue
            post(account_name(g), g["amount"], "Opening balance from Rent Manager", "general")

    return Conversion(
        prop,
        agreements,
        len(pull.units),
        len(pull.leases) + len(former),
        len(pull.leases),
        len(former),
        charges,
        postings,
        known,
    )


def tie_out(ledger: Engine, pull: Pull, conv: Conversion):
    """Map Rent Manager's keys, file the month end's figures and compare them."""
    figures = []
    for tenant_id, amount in sorted(pull.balances.items()):
        figures.append(ExternalFigure("tenant_balance", str(tenant_id), amount))
    for tenant_id, amount in sorted(pull.deposits.items()):
        figures.append(ExternalFigure("deposit_held", str(tenant_id), amount))
    for g in pull.gl:
        figures.append(ExternalFigure("gl_balance", g["reference"], g["amount"], g["name"]))
    with Session(ledger) as s:
        for tenant_id, agreement in conv.agreements.items():
            map_tenant(s, conv.property_id, str(tenant_id), agreement)
        for g in pull.gl:
            map_gl_account(s, conv.property_id, g["reference"], account_name(g))
        content = b"\n".join(pull.sources[k] for k in sorted(pull.sources))
        run = file_run(
            s,
            conv.property_id,
            pull.as_of,
            export_content=content,
            export_name=f"rent-manager-pull-{pull.as_of}",
            figures=figures,
        )
        s.commit()
    return compare(ledger, run)
