"""Collectibility, write-offs and credit losses (decision 0084).

US GAAP draws a line through a community's receivables:

- **Lease income** (rent, a lease's other charges, its late fees) is under ASC 842. A lessor
  assesses whether a lease's payments are probable of collection (ASC 842-30-25-12). While
  they are not, lease income is limited to the cash received, and income already recognized
  in excess of it is reversed as a current-period adjustment (ASC 842-30-25-13). When they
  become probable again, the difference is recognized at once. Operating lease receivables
  are outside the credit-loss model (ASC 326-20-15-3(g)), so a write-off reduces lease
  income, not a bad debt expense.
- **Every other receivable** (a stay, an amenity booking, a fee for a service) is under
  ASC 326-20: an allowance for expected credit losses is kept against it (ASC 326-20-30-1),
  its change posted to Credit loss expense, and a write-off is charged to the allowance
  (ASC 326-20-35-8).

Here a lease that is not probable carries a reserve on each open charge: its lease income
is moved into the Allowance for uncollectible lease income, and given back as cash is
applied to the charge. The charge, its own posting and the household's balance never
change; the reserve is beside them. A write-off credits the charge and the receivable.

Rulings held for the owner's veto (decision 0084):
- A lease is probable until a person assesses it otherwise, with the reason.
- A lease charge is written off only once its lease is assessed not probable or has ended;
  forgiving rent on a live, collectible lease is a concession, not a write-off.
- The credit-loss allowance is a person's estimate each month, set from the historical loss
  rate on non-lease charges over the last twelve months and adjusted for current conditions
  (ASC 326-20-30-9), with its basis in words.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, record_context, use_books

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
LEASE_ALLOWANCE = "Allowance for uncollectible lease income"
CREDIT_ALLOWANCE = "Allowance for credit losses"
CREDIT_LOSS = "Credit loss expense"
RECEIVABLE = "Resident receivables"
LEASE_TYPES = ("residential_lease", "lot_lease", "commercial_lease")
BUCKETS = (
    ("current", "Current", None, 0),
    ("d30", "1 To 30 Days", 1, 30),
    ("d60", "31 To 60 Days", 31, 60),
    ("d90", "61 To 90 Days", 61, 90),
    ("over90", "Over 90 Days", 91, None),
)


class Refused(ValueError):
    """The step cannot be taken as asked; the message says why."""


def _at_noon(d: date) -> datetime:
    return datetime.combine(d, time(12))


def _rows(conn, sql: str, **p) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), p).mappings().all()]


def _val(conn, sql: str, **p):
    return conn.execute(text(sql), p).scalar()


def latest(conn, agreement_id: uuid.UUID) -> dict | None:
    """The assessment that stands, or None (probable: nobody has said otherwise)."""
    rows = _rows(
        conn,
        "SELECT c.probable, c.assessed_on, c.why, c.at, concat_ws(' ', p.given_name, "
        "p.family_name) AS who FROM ledger.collectibility c LEFT JOIN identity.party p "
        "ON p.id = c.by_party WHERE c.agreement_id = :a ORDER BY c.at DESC LIMIT 1",
        a=agreement_id,
    )
    return rows[0] if rows else None


def is_probable(conn, agreement_id: uuid.UUID) -> bool:
    found = latest(conn, agreement_id)
    return True if found is None else bool(found["probable"])


def reserved_on(conn, agreement_id: uuid.UUID) -> Decimal:
    """Lease income held back on the agreement's charges."""
    return Decimal(
        _val(
            conn,
            "SELECT coalesce(sum(r.reserved), 0) FROM ledger.charge_reserved r "
            "JOIN ledger.charge c ON c.id = r.charge_id WHERE c.agreement_id = :a",
            a=agreement_id,
        )
    ).quantize(CENT)


def _charge(conn, charge_id: uuid.UUID) -> dict:
    return _rows(
        conn,
        "SELECT oc.id, oc.agreement_id, oc.property_id, oc.party_id, oc.code, oc.amount, "
        "oc.open_amount, oc.transaction_id, k.lease_income, a.issuing_entity_id, a.status, "
        "coalesce(r.reserved, 0) AS reserved FROM ledger.open_charge oc "
        "JOIN ledger.charge_kind k ON k.charge_id = oc.id "
        "JOIN agreement.agreement a ON a.id = oc.agreement_id "
        "LEFT JOIN ledger.charge_reserved r ON r.charge_id = oc.id WHERE oc.id = :c",
        c=charge_id,
    )[0]


def _income_account(s, charge: dict) -> Account:
    """The lease income account a charge was billed to. A returned payment carries none of
    its own; its income is the lease's rent account."""
    conn = s.connection()
    account_id = _val(
        conn,
        "SELECT account_id FROM ledger.journal_line WHERE transaction_id = :t "
        "AND account_type IN ('OPERATING_REVENUE', 'NON_OPERATING_REVENUE') "
        "ORDER BY id LIMIT 1",
        t=charge["transaction_id"],
    )
    if account_id is None:
        books = use_books(s, charge["issuing_entity_id"])
        name = _val(
            conn,
            "SELECT ledger_account FROM agreement.charge_schedule WHERE agreement_id = :a "
            "AND frequency = 'monthly' ORDER BY (code IN ('rent', 'lot_rent')) DESC, "
            "amount DESC LIMIT 1",
            a=charge["agreement_id"],
        )
        return books[name or "Lot rent"]
    return s.get(Account, account_id)


def _post(s, charge, main, line, amount, *, on, narration, credited):
    t = draft(
        s,
        JournalEntry,
        main,
        [(line, amount)],
        narration=narration,
        when=_at_noon(on),
        credited=credited,
    )
    record_context(
        s,
        t.id,
        "receivables",
        property_id=charge["property_id"],
        party_id=charge["party_id"],
        agreement_id=charge["agreement_id"],
    )
    t.post(s)
    return t


def _move(s, charge: dict, kind: str, amount: Decimal, *, on: date) -> None:
    """Reserve (Dr lease income, Cr allowance) or release (the reverse) on one charge."""
    books = use_books(s, charge["issuing_entity_id"])
    allowance = ensure_account(s, books, LEASE_ALLOWANCE)
    income = _income_account(s, charge)
    words = (
        "Lease income reserved: collection not probable"
        if kind == "reserve"
        else "Lease income recognized as collected"
    )
    t = _post(
        s, charge, allowance, income, amount, on=on, narration=words, credited=kind == "reserve"
    )
    s.connection().execute(
        text(
            "INSERT INTO ledger.charge_reserve (charge_id, kind, amount, transaction_id) "
            "VALUES (:c, :k, :amt, :t)"
        ),
        {"c": charge["id"], "k": kind, "amt": amount, "t": t.id},
    )


# Hooks for the receivables service -----------------------------------------------------------


def reserve_new_charge(s, charge_id: uuid.UUID, on: date) -> None:
    """A lease charge billed while its lease is not probable is reserved as it posts."""
    conn = s.connection()
    ch = _charge(conn, charge_id)
    if not ch["lease_income"] or is_probable(conn, ch["agreement_id"]):
        return
    held = ch["open_amount"] - ch["reserved"]
    if held > 0:
        _move(s, ch, "reserve", held, on=on)


def release_on_cash(s, charge_id: uuid.UUID, amount: Decimal, on: date) -> None:
    """Cash applied to a reserved charge is lease income now (ASC 842-30-25-13)."""
    ch = _charge(s.connection(), charge_id)
    give = min(amount, ch["reserved"])
    if give > 0:
        _move(s, ch, "release", give, on=on)


# A person's assessment -----------------------------------------------------------------------


def assess(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    probable: bool,
    on: date,
    why: str,
    by_party: uuid.UUID | None,
) -> Decimal:
    """Record whether the lease's payments are probable of collection, and move its open
    lease charges' income to match: reserved when not probable, given back when probable.
    Returns the lease income moved (negative when reserved)."""
    why = (why or "").strip()
    if len(why) < 3:
        raise Refused("Say why: what shows the payments are, or are not, probable.")
    with engine.connect() as c:
        a = _rows(c, "SELECT type, status FROM agreement.agreement WHERE id = :a", a=agreement_id)
        if not a or a[0]["type"] not in LEASE_TYPES:
            raise Refused("Collectibility is assessed on a lease.")
        if is_probable(c, agreement_id) == probable and latest(c, agreement_id) is not None:
            raise Refused(
                "That is already the assessment on file."
                if not probable
                else "The lease is already assessed as probable."
            )
        charges = [
            r["id"]
            for r in _rows(
                c,
                "SELECT oc.id FROM ledger.open_charge oc JOIN ledger.charge_kind k "
                "ON k.charge_id = oc.id LEFT JOIN ledger.charge_reserved r "
                "ON r.charge_id = oc.id WHERE oc.agreement_id = :a AND k.lease_income "
                "AND (oc.open_amount > 0 OR coalesce(r.reserved, 0) > 0) ORDER BY oc.due_on",
                a=agreement_id,
            )
        ]
    with unit_of_work(engine) as s:
        s.connection().execute(
            text(
                "INSERT INTO ledger.collectibility (agreement_id, probable, assessed_on, why, "
                "by_party) VALUES (:a, :p, :d, :w, :b)"
            ),
            {"a": agreement_id, "p": probable, "d": on, "w": why, "b": by_party},
        )
    moved = ZERO
    for charge_id in charges:
        with unit_of_work(engine) as s:
            ch = _charge(s.connection(), charge_id)
            if probable and ch["reserved"] > 0:
                _move(s, ch, "release", ch["reserved"], on=on)
                moved += ch["reserved"]
            elif not probable and ch["open_amount"] - ch["reserved"] > 0:
                take = ch["open_amount"] - ch["reserved"]
                _move(s, ch, "reserve", take, on=on)
                moved -= take
    return moved


# Write-offs ----------------------------------------------------------------------------------


def write_off(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    on: date,
    why: str,
    by_party: uuid.UUID | None,
    charge_ids: list[uuid.UUID] | None = None,
) -> Decimal:
    """Write off the agreement's open charges (or those named) as uncollectible. Lease
    income comes off its reserve first, then off lease income; any other receivable is
    charged to the Allowance for credit losses. Returns the amount written off."""
    why = (why or "").strip()
    if len(why) < 3:
        raise Refused("Say why the balance cannot be collected.")
    with engine.connect() as c:
        a = _rows(c, "SELECT type, status FROM agreement.agreement WHERE id = :a", a=agreement_id)
        if not a:
            raise Refused("No such agreement.")
        ended = a[0]["status"] in ("ended", "cancelled")
        probable = is_probable(c, agreement_id)
        rows = _rows(
            c,
            "SELECT oc.id, k.lease_income FROM ledger.open_charge oc JOIN ledger.charge_kind k "
            "ON k.charge_id = oc.id WHERE oc.agreement_id = :a AND oc.open_amount > 0 "
            "AND (CAST(:ids AS uuid[]) IS NULL OR oc.id = ANY (CAST(:ids AS uuid[]))) "
            "ORDER BY oc.due_on",
            a=agreement_id,
            ids=[str(i) for i in charge_ids] if charge_ids else None,
        )
    if not rows:
        raise Refused("Nothing is open to write off.")
    if any(r["lease_income"] for r in rows) and probable and not ended:
        raise Refused(
            "Lease charges are written off once the lease is assessed not probable of "
            "collection or has ended. Forgiving rent on a live lease is a concession."
        )
    total = ZERO
    for r in rows:
        with unit_of_work(engine) as s:
            conn = s.connection()
            ch = _charge(conn, r["id"])
            books = use_books(s, ch["issuing_entity_id"])
            receivable = books[RECEIVABLE]
            parts: list[tuple[Account, Decimal, str]] = []
            open_amount = ch["open_amount"]
            if ch["lease_income"]:
                from_reserve = min(ch["reserved"], open_amount)
                if from_reserve > 0:
                    parts.append(
                        (ensure_account(s, books, LEASE_ALLOWANCE), from_reserve, "reserve")
                    )
                rest = open_amount - from_reserve
                if rest > 0:
                    parts.append((_income_account(s, ch), rest, "income"))
            else:
                parts.append((ensure_account(s, books, CREDIT_ALLOWANCE), open_amount, "credit"))
            for account, amount, kind in parts:
                t = _post(
                    s,
                    ch,
                    receivable,
                    account,
                    amount,
                    on=on,
                    narration=f"Written off: {why}"[:240],
                    credited=True,
                )
                conn.execute(
                    text(
                        "INSERT INTO ledger.charge_credit (charge_id, amount, reason, "
                        "transaction_id) VALUES (:c, :amt, :r, :t)"
                    ),
                    {"c": ch["id"], "amt": amount, "r": f"Written off: {why}"[:240], "t": t.id},
                )
                conn.execute(
                    text(
                        "INSERT INTO ledger.write_off (charge_id, lease_income, amount, "
                        "written_off_on, why, transaction_id, by_party) VALUES (:c, :l, :amt, "
                        ":d, :w, :t, :b)"
                    ),
                    {
                        "c": ch["id"],
                        "l": ch["lease_income"],
                        "amt": amount,
                        "d": on,
                        "w": why,
                        "t": t.id,
                        "b": by_party,
                    },
                )
                if kind == "reserve":
                    conn.execute(
                        text(
                            "INSERT INTO ledger.charge_reserve (charge_id, kind, amount, "
                            "transaction_id) VALUES (:c, 'write_off', :amt, :t)"
                        ),
                        {"c": ch["id"], "amt": amount, "t": t.id},
                    )
                total += amount
    return total


# Credit losses on other receivables (ASC 326-20) ----------------------------------------------


def _balance(conn, entity_id, name: str, before: date) -> Decimal:
    return Decimal(
        _val(
            conn,
            "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
            "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.entity_id = :e "
            "AND lower(acc.name) = :n AND j.transaction_date < :d",
            e=entity_id,
            n=name.lower(),
            d=before,
        )
    ).quantize(CENT)


def allowance_balance(conn, entity_id, as_of: date) -> Decimal:
    """The Allowance for credit losses at the end of `as_of` (a positive amount)."""
    return -_balance(conn, entity_id, CREDIT_ALLOWANCE, as_of + timedelta(days=1))


def estimate(conn, entity_id, as_of: date) -> dict:
    """What a person needs to set the allowance: the non-lease receivables open at `as_of`
    by age, the loss rate of the last twelve months, and the allowance that rate gives."""
    after = as_of + timedelta(days=1)
    open_rows = _rows(
        conn,
        "SELECT c.id, c.due_on, c.amount "
        "  - coalesce((SELECT sum(pa.amount) FROM ledger.payment_application pa "
        "      JOIN ledger.transaction t ON t.id = pa.transaction_id "
        "      WHERE pa.charge_id = c.id AND t.transaction_date < :after), 0) "
        "  - coalesce((SELECT sum(x.amount) FROM ledger.charge_credit x "
        "      JOIN ledger.transaction t ON t.id = x.transaction_id "
        "      WHERE x.charge_id = c.id AND t.transaction_date < :after), 0) AS open_amount "
        "FROM ledger.charge c JOIN ledger.charge_kind k ON k.charge_id = c.id "
        "JOIN agreement.agreement a ON a.id = c.agreement_id "
        "JOIN ledger.transaction ct ON ct.id = c.transaction_id "
        "WHERE a.issuing_entity_id = :e AND NOT k.lease_income AND ct.transaction_date < :after",
        e=entity_id,
        after=after,
    )
    buckets = {k: ZERO for k, *_ in BUCKETS}
    for r in open_rows:
        amt = Decimal(r["open_amount"]).quantize(CENT)
        if amt <= 0:
            continue
        late = (as_of - r["due_on"]).days
        for key, _w, lo, hi in BUCKETS:
            if (lo is None or late >= lo) and (hi is None or late <= hi):
                buckets[key] += amt
                break
    open_total = sum(buckets.values(), ZERO)
    start = as_of.replace(year=as_of.year - 1) + timedelta(days=1)
    billed = Decimal(
        _val(
            conn,
            "SELECT coalesce(sum(c.amount), 0) FROM ledger.charge c JOIN ledger.charge_kind k "
            "ON k.charge_id = c.id JOIN agreement.agreement a ON a.id = c.agreement_id "
            "JOIN ledger.transaction t ON t.id = c.transaction_id WHERE a.issuing_entity_id = :e "
            "AND NOT k.lease_income AND t.transaction_date >= :s AND t.transaction_date < :after",
            e=entity_id,
            s=start,
            after=after,
        )
    )
    lost = Decimal(
        _val(
            conn,
            "SELECT coalesce(sum(w.amount), 0) FROM ledger.write_off w JOIN ledger.charge c "
            "ON c.id = w.charge_id JOIN agreement.agreement a ON a.id = c.agreement_id "
            "WHERE a.issuing_entity_id = :e AND NOT w.lease_income AND w.written_off_on >= :s "
            "AND w.written_off_on <= :d",
            e=entity_id,
            s=start,
            d=as_of,
        )
    )
    rate = (lost / billed).quantize(Decimal("0.0001"), ROUND_HALF_UP) if billed else None
    suggested = (open_total * rate).quantize(CENT, ROUND_HALF_UP) if rate is not None else None
    return {
        "as_of": as_of,
        "buckets": [(key, words, buckets[key]) for key, words, *_ in BUCKETS],
        "open": open_total,
        "billed_12m": billed.quantize(CENT),
        "written_off_12m": lost.quantize(CENT),
        "loss_rate": rate,
        "suggested": suggested,
        "allowance": allowance_balance(conn, entity_id, as_of),
        "set": _rows(
            conn,
            "SELECT allowance, basis, at FROM ledger.credit_loss WHERE entity_id = :e "
            "AND as_of = :d ORDER BY at DESC LIMIT 1",
            e=entity_id,
            d=as_of,
        ),
    }


def record_allowance(
    s,
    entity_id,
    *,
    as_of: date,
    allowance: Decimal,
    basis: str,
    by_party,
    when: datetime,
    subledger: str,
) -> int | None:
    """Move the Allowance for credit losses to `allowance` at `as_of`, the change to Credit
    loss expense, and record it with its basis. Returns the posting (None if no change)."""
    allowance = Decimal(allowance).quantize(CENT)
    if allowance < 0:
        raise Refused("An allowance is zero or more.")
    basis = (basis or "").strip()
    if len(basis) < 3:
        raise Refused("Give the basis: the loss rate used and any adjustment for conditions.")
    conn = s.connection()
    change = allowance - allowance_balance(conn, entity_id, as_of)
    txn = None
    if change:
        books = use_books(s, entity_id)
        allowance_acc = ensure_account(s, books, CREDIT_ALLOWANCE)
        expense = ensure_account(s, books, CREDIT_LOSS)
        t = draft(
            s,
            JournalEntry,
            allowance_acc,
            [(expense, abs(change))],
            narration=f"Allowance for credit losses set to {allowance:,.2f}",
            when=when,
            credited=change > 0,
        )
        record_context(s, t.id, subledger, property_id=entity_id)
        t.post(s)
        txn = t.id
    conn.execute(
        text(
            "INSERT INTO ledger.credit_loss (entity_id, as_of, allowance, change, basis, "
            "transaction_id, by_party) VALUES (:e, :d, :a, :c, :b, :t, :p)"
        ),
        {
            "e": entity_id,
            "d": as_of,
            "a": allowance,
            "c": change,
            "b": basis,
            "t": txn,
            "p": by_party,
        },
    )
    return txn
