"""The fixed asset register and depreciation (decision 0083).

US GAAP for property, plant and equipment (ASC 360):

- An asset is carried at cost (ASC 360-10-30-1). Its cost is depreciated over its useful
  life on a systematic and rational basis; land is not depreciated (ASC 360-10-35-4).
  Here: straight-line, monthly, starting the first month after the month it is placed in
  service, to its salvage value.
- When events show the carrying amount may not be recoverable, the asset is tested and an
  impairment loss written down to fair value (ASC 360-10-35-17, 35-21). The loss is a
  person's judgment, recorded here with its reason; depreciation then continues on the new
  carrying amount over the remaining life (ASC 360-10-35-20).
- On disposal the cost and accumulated depreciation leave the books and the difference from
  the proceeds is a gain or loss (ASC 360-10-40-5).

Each month's depreciation is computed as what remains to depreciate over the months that
remain, so an impairment and the cents of rounding are absorbed and the last month lands
exactly on salvage.

Rulings held for the owner's veto: the useful lives in `LIVES`; depreciation starts the
month after the month placed in service; one Accumulated depreciation account per entity.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, open_date, record_context, use_books

CENT = Decimal("0.01")
ZERO = Decimal(0)

ACCUMULATED = "Accumulated depreciation"
EXPENSE = "Depreciation expense"
IMPAIRMENT = "Impairment loss"
DISPOSAL = "Gain or loss on disposal of assets"

# Class: (words, default useful life in months or None, the account its cost sits in).
CLASSES: dict[str, tuple[str, int | None, str]] = {
    "land": ("Land", None, "Land"),
    "land_improvement": ("Land Improvements", 15 * 12, "Buildings and improvements"),
    "building": ("Building", 40 * 12, "Buildings and improvements"),
    "building_improvement": ("Building Improvement", 15 * 12, "Buildings and improvements"),
    "equipment": ("Equipment", 10 * 12, "Furniture, fixtures and equipment"),
    "furniture": ("Furniture And Fixtures", 7 * 12, "Furniture, fixtures and equipment"),
    "vehicle": ("Vehicle", 5 * 12, "Furniture, fixtures and equipment"),
    "computer": ("Computer Equipment", 3 * 12, "Furniture, fixtures and equipment"),
}


class Refused(ValueError):
    """The step cannot be taken as asked; the message says why."""


@dataclass(frozen=True)
class Carrying:
    cost: Decimal
    accumulated: Decimal  # depreciation and impairment, positive
    months_done: int

    @property
    def amount(self) -> Decimal:
        return self.cost - self.accumulated


def _first(d: date) -> date:
    return d.replace(day=1)


def _next(m: date) -> date:
    return (m.replace(day=28) + timedelta(days=4)).replace(day=1)


def _month_end(m: date) -> datetime:
    return datetime.combine(_next(m) - timedelta(days=1), time(23, 30))


def _q(v) -> Decimal:
    return Decimal(v).quantize(CENT, ROUND_HALF_UP)


def _post(s, entity_id, *, debit: str, credit: str, amount: Decimal, narration: str, when):
    books = use_books(s, entity_id)
    for label in (debit, credit):
        if label not in books.accounts:
            ensure_account(s, books, label)
    t = draft(
        s,
        JournalEntry,
        books[credit],
        [(books[debit], amount)],
        narration=narration,
        when=when,
        credited=True,
    )
    record_context(s, t.id, "capital", property_id=entity_id)
    t.post(s)
    return t.id


def asset(conn, asset_id) -> dict:
    row = (
        conn.execute(text("SELECT * FROM capital.asset WHERE id = :a"), {"a": asset_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise Refused("No such asset.")
    return dict(row)


def carrying(conn, asset_id) -> Carrying:
    a = asset(conn, asset_id)
    r = (
        conn.execute(
            text(
                "SELECT coalesce(sum(amount) FILTER (WHERE kind IN ('depreciation', "
                "'impairment')), 0) AS acc, count(*) FILTER (WHERE kind = 'depreciation') "
                "AS n FROM capital.posting WHERE asset_id = :a"
            ),
            {"a": asset_id},
        )
        .mappings()
        .one()
    )
    return Carrying(Decimal(a["cost"]), Decimal(r["acc"]), int(r["n"]))


def register(
    engine: Engine,
    entity_id: uuid.UUID,
    *,
    name: str,
    asset_class: str,
    cost: Decimal,
    placed_in_service: date,
    by_party: uuid.UUID | None = None,
    life_months: int | None = None,
    salvage: Decimal = ZERO,
    moved_from: str | None = "Capital improvements",
    source_bill_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Put an asset on the register. Its cost moves from the account it was coded to
    (`moved_from`, by default Capital improvements, where payables codes capital spending)
    into its class's account. `moved_from=None` registers an asset whose cost is already in
    its class's account (a conversion's opening balance)."""
    if asset_class not in CLASSES:
        raise Refused("Choose the asset's class.")
    words, default_life, account = CLASSES[asset_class]
    cost = _q(cost)
    salvage = _q(salvage)
    if cost <= 0:
        raise Refused("An asset's cost is above zero.")
    if salvage >= cost:
        raise Refused("Salvage value is less than cost.")
    life = None if asset_class == "land" else (life_months or default_life)
    if asset_class == "land" and life_months:
        raise Refused("Land is not depreciated, so it has no useful life (ASC 360-10-35-4).")
    if life is not None and not 12 <= life <= 1200:
        raise Refused("A useful life is between 1 and 100 years.")
    name = (name or "").strip()
    if len(name) < 2:
        raise Refused("Name the asset.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        aid = conn.execute(
            text(
                "INSERT INTO capital.asset (entity_id, name, asset_class, cost_account, cost, "
                "salvage, placed_in_service, life_months, source_bill_id, registered_by) "
                "VALUES (:e, :n, :c, :acct, :cost, :sv, :p, :l, :b, :by) RETURNING id"
            ),
            {
                "e": entity_id,
                "n": name,
                "c": asset_class,
                "acct": account,
                "cost": cost,
                "sv": salvage,
                "p": placed_in_service,
                "l": life,
                "b": source_bill_id,
                "by": by_party,
            },
        ).scalar_one()
        tx = None
        if moved_from and moved_from != account:
            tx = _post(
                s,
                entity_id,
                debit=account,
                credit=moved_from,
                amount=cost,
                narration=f"{name} placed in service ({words})",
                when=datetime.combine(placed_in_service, time(12)),
            )
        conn.execute(
            text(
                "INSERT INTO capital.posting (asset_id, kind, month, amount, transaction_id) "
                "VALUES (:a, 'register', :m, :amt, :t)"
            ),
            {"a": aid, "m": _first(placed_in_service), "amt": cost, "t": tx},
        )
        return aid


def depreciation_for(a: dict, c: Carrying, month: date) -> Decimal:
    """The depreciation an asset takes for `month` (zero where it takes none)."""
    if a["life_months"] is None:
        return ZERO
    first = _next(_first(a["placed_in_service"]))
    if month < first:
        return ZERO
    if a["disposed_on"] is not None and month >= _first(a["disposed_on"]):
        return ZERO
    left = a["life_months"] - c.months_done
    remaining = c.amount - Decimal(a["salvage"])
    if left <= 0 or remaining <= 0:
        return ZERO
    return remaining if left == 1 else _q(remaining / left)


def depreciate(engine: Engine, entity_id: uuid.UUID, through: date) -> int:
    """Post every month's depreciation not yet posted, for every asset of the entity, up to
    and including the month of `through`. Safe to run again: a month is posted once."""
    last = _first(through)
    with engine.connect() as c:
        ids = [
            r[0]
            for r in c.execute(
                text(
                    "SELECT id FROM capital.asset WHERE entity_id = :e AND life_months IS NOT "
                    "NULL ORDER BY placed_in_service, id"
                ),
                {"e": entity_id},
            )
        ]
    posted = 0
    for aid in ids:
        with unit_of_work(engine) as s:
            conn = s.connection()
            a = asset(conn, aid)
            done = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT month FROM capital.posting WHERE asset_id = :a "
                        "AND kind = 'depreciation'"
                    ),
                    {"a": aid},
                )
            }
            m = _next(_first(a["placed_in_service"]))
            while m <= last:
                if m not in done:
                    amount = depreciation_for(a, carrying(conn, aid), m)
                    if amount <= 0:
                        break
                    tx = _post(
                        s,
                        entity_id,
                        debit=EXPENSE,
                        credit=ACCUMULATED,
                        amount=amount,
                        narration=f"Depreciation, {a['name']}, {m:%B %Y}",
                        when=open_date(s, entity_id, _month_end(m)),
                    )
                    conn.execute(
                        text(
                            "INSERT INTO capital.posting (asset_id, kind, month, amount, "
                            "transaction_id) VALUES (:a, 'depreciation', :m, :amt, :t)"
                        ),
                        {"a": aid, "m": m, "amt": amount, "t": tx},
                    )
                    posted += 1
                m = _next(m)
    return posted


def unposted(conn, entity_id: uuid.UUID, through: date) -> list[dict]:
    """Assets owing depreciation for a month up to `through` that has not posted."""
    last = _first(through)
    out = []
    for a in conn.execute(
        text("SELECT * FROM capital.asset WHERE entity_id = :e AND life_months IS NOT NULL"),
        {"e": entity_id},
    ).mappings():
        a = dict(a)
        c = carrying(conn, a["id"])
        m = _next(_first(a["placed_in_service"]))
        done = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT month FROM capital.posting WHERE asset_id = :a AND kind = "
                    "'depreciation'"
                ),
                {"a": a["id"]},
            )
        }
        while m <= last:
            if m not in done and depreciation_for(a, c, m) > 0:
                out.append({"id": a["id"], "name": a["name"], "month": m})
                break
            m = _next(m)
    return out


def impair(
    engine: Engine, asset_id, *, fair_value: Decimal, on: date, why: str, by_party=None
) -> int:
    """Write an asset down to fair value after a recoverability test (ASC 360-10-35-17)."""
    why = (why or "").strip()
    if len(why) < 10:
        raise Refused(
            "Say what showed the asset may not be recoverable and how fair value was measured."
        )
    with unit_of_work(engine) as s:
        conn = s.connection()
        a = asset(conn, asset_id)
        loss = _q(carrying(conn, asset_id).amount - _q(fair_value))
        if loss <= 0:
            raise Refused("Fair value is not below the carrying amount: there is no loss.")
        tx = _post(
            s,
            a["entity_id"],
            debit=IMPAIRMENT,
            credit=ACCUMULATED,
            amount=loss,
            narration=f"Impairment, {a['name']}: {why}",
            when=datetime.combine(on, time(12)),
        )
        conn.execute(
            text(
                "INSERT INTO capital.posting (asset_id, kind, month, amount, transaction_id, "
                "why) VALUES (:a, 'impairment', :m, :amt, :t, :w)"
            ),
            {"a": asset_id, "m": _first(on), "amt": loss, "t": tx, "w": why},
        )
        return tx


def dispose(
    engine: Engine, asset_id, *, on: date, proceeds: Decimal, bank_account: str | None = None
) -> Decimal:
    """Take an asset off the books on its disposal date: cost and accumulated depreciation
    out, any proceeds in, the difference a gain (positive) or loss (ASC 360-10-40-5).
    Depreciation through the month before disposal must have posted first."""
    proceeds = _q(proceeds)
    with unit_of_work(engine) as s:
        conn = s.connection()
        a = asset(conn, asset_id)
        if a["disposed_on"] is not None:
            raise Refused("This asset is already disposed of.")
        if on < a["placed_in_service"]:
            raise Refused("An asset is disposed of after it is placed in service.")
        before = _first(on) - timedelta(days=1)
        if any(u["id"] == asset_id for u in unposted(conn, a["entity_id"], before)):
            raise Refused("Post depreciation through the month before disposal first.")
        if proceeds > 0 and not bank_account:
            raise Refused("Name the bank account the proceeds went to.")
        c = carrying(conn, asset_id)
        gain = proceeds - c.amount
        books = use_books(s, a["entity_id"])
        for label in (a["cost_account"], ACCUMULATED, DISPOSAL):
            if label not in books.accounts:
                ensure_account(s, books, label)
        if proceeds and bank_account not in books.accounts:
            raise Refused("No such bank account in the entity's books.")
        when = datetime.combine(on, time(12))
        # The cost leaves against accumulated depreciation, the proceeds up to the carrying
        # amount, and any loss; a gain is a second entry, proceeds against the gain.
        lines = [(books[ACCUMULATED], c.accumulated)] if c.accumulated else []
        if min(proceeds, c.amount) > 0:
            lines.append((books.accounts[bank_account], min(proceeds, c.amount)))
        if gain < 0:
            lines.append((books[DISPOSAL], -gain))
        t = draft(
            s,
            JournalEntry,
            books[a["cost_account"]],
            lines,
            narration=f"Disposal, {a['name']}",
            when=when,
            credited=True,
        )
        record_context(s, t.id, "capital", property_id=a["entity_id"])
        t.post(s)
        if gain > 0:
            _post(
                s,
                a["entity_id"],
                debit=bank_account,
                credit=DISPOSAL,
                amount=gain,
                narration=f"Gain on disposal, {a['name']}",
                when=when,
            )
        conn.execute(
            text("UPDATE capital.asset SET disposed_on = :d WHERE id = :a"),
            {"d": on, "a": asset_id},
        )
        conn.execute(
            text(
                "INSERT INTO capital.posting (asset_id, kind, month, amount, transaction_id) "
                "VALUES (:a, 'disposal', :m, :amt, :t)"
            ),
            {"a": asset_id, "m": _first(on), "amt": gain, "t": t.id},
        )
        return gain


def register_rows(conn, entity_ids) -> list[dict]:
    """The register for a screen: each asset with its carrying amount."""
    rows = conn.execute(
        text(
            "SELECT a.*, coalesce(sum(p.amount) FILTER (WHERE p.kind IN ('depreciation', "
            "'impairment')), 0) AS accumulated FROM capital.asset a LEFT JOIN capital.posting p "
            "ON p.asset_id = a.id WHERE a.entity_id = ANY(:e) GROUP BY a.id "
            "ORDER BY a.placed_in_service DESC, a.name"
        ),
        {"e": list(entity_ids)},
    ).mappings()
    out = []
    for r in rows:
        r = dict(r)
        r["class_words"] = CLASSES[r["asset_class"]][0]
        r["carrying"] = Decimal(r["cost"]) - Decimal(r["accumulated"])
        out.append(r)
    return out
