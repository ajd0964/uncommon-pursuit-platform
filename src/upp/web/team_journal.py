"""Journal entries and the chart of accounts (decision 0076; register F05.01).

A manual journal entry has as many lines as it needs, each to an account chosen from the
property's chart, and posts only when its debits equal its credits. A posted entry is never
edited: it is reversed by an equal and opposite entry, which needs the Delete right (Ara
2026-12-10: deletion is a permissions feature). A posting into a closed month is refused by
the ledger itself. The chart takes new accounts of any of the ledger's types and renames;
an account's type is fixed once it exists, because its history is reported under it."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from python_accounting.models import Account, LineItem
from python_accounting.transactions import JournalEntry

from upp.ledger import unit_of_work
from upp.ledger.books import STANDARD_CHART, ensure_reporting_period, record_context, use_books
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, day_of, money_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_households import _prop

router = APIRouter(prefix="/team/ledger")

FLASHES.update(
    {
        "journal_posted": ("ok", "Journal entry posted."),
        "journal_reversed": ("ok", "Reversed by an equal and opposite entry."),
        "account_added": ("ok", "Account added to the chart."),
        "account_renamed": ("ok", "Account renamed."),
    }
)

LINES = 8
ACCOUNT_TYPES = [(t.name, t.value) for t in Account.AccountType]
TYPE_WORDS = dict(ACCOUNT_TYPES)


def _chart(d, property_id) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT a.id, a.account_code AS code, a.name, a.account_type::text AS type, "
            "(SELECT count(*) FROM ledger.ledger l WHERE l.post_account_id = a.id) AS lines "
            "FROM ledger.account a JOIN ledger.entity_book b ON b.ledger_entity_id = "
            "a.entity_id WHERE b.entity_id = :p ORDER BY a.account_code, a.name",
            p=property_id,
        )
    ]


def _account_options(d, property_id) -> list[tuple]:
    return [(a["id"], f"{a['code']} · {a['name']}") for a in _chart(d, property_id)]


# Journal entries ---------------------------------------------------------------------------


@router.get("/journal")
def journal(request: Request):
    with team_door(request) as d:
        prop = _prop(d)
        rows = d.rows(
            "SELECT t.id, t.transaction_no, t.transaction_date AS at, t.narration, "
            "t.main_account_amount AS amount, EXISTS (SELECT 1 FROM ledger.transaction r "
            "WHERE r.reference = 'REV-' || t.id) AS reversed FROM ledger.transaction t "
            "JOIN ledger.posting_context c ON c.transaction_id = t.id WHERE c.property_id = :p "
            "AND c.subledger = 'general' AND t.transaction_type = 'JOURNAL_ENTRY' "
            "ORDER BY t.transaction_date DESC, t.id DESC LIMIT 500",
            p=prop["id"],
        )
        return page(request, "team/journal.html", d, **_base(d, "ledger"), rows=rows)


def _new_page(request, d, *, problem=None, f=None, status=200):
    prop = _prop(d)
    resp = page(
        request,
        "team/journal_new.html",
        d,
        **_base(d, "ledger"),
        accounts=_account_options(d, prop["id"]),
        slots=range(LINES),
        today=date.today().isoformat(),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/journal/new")
def new_journal(request: Request):
    with team_door(request) as d:
        return _new_page(request, d)


def _lines(form, accounts: set[str]) -> list[tuple[int, Decimal, bool, str | None]]:
    out = []
    for i in range(LINES):
        acc = form.get(f"line_{i}_account") or ""
        dr = money_of(form, f"line_{i}_debit", f"line {i + 1} debit")
        cr = money_of(form, f"line_{i}_credit", f"line {i + 1} credit")
        if not acc and not dr and not cr:
            continue
        if acc not in accounts:
            raise Refused(f"Choose the account on line {i + 1} from the chart.")
        if bool(dr) == bool(cr):
            raise Refused(f"Line {i + 1} takes a debit or a credit, not both and not neither.")
        out.append((int(acc), dr or cr, bool(cr), text_of(form, f"line_{i}_memo", 120)))
    if len(out) < 2:
        raise Refused("A journal entry has at least two lines.")
    debits = sum(a for _, a, c, _ in out if not c)
    credits = sum(a for _, a, c, _ in out if c)
    if debits != credits:
        raise Refused(
            f"Debits ({debits:,.2f}) and credits ({credits:,.2f}) differ by "
            f"{abs(debits - credits):,.2f}. An entry posts only when they are equal."
        )
    return out


def _post(request, property_id, when: date, narration: str, lines, reference=None) -> int:
    """Post one compound journal entry and its context in a single transaction."""
    try:
        with unit_of_work(request.app.state.ledger) as s:
            books = use_books(s, property_id)
            at = datetime.combine(when, time(12))
            ensure_reporting_period(s, books.ledger_entity.id, at)
            (main_acc, main_amt, main_cr, _), rest = lines[0], lines[1:]
            t = JournalEntry(
                narration=narration,
                transaction_date=at,
                account_id=main_acc,
                entity_id=books.ledger_entity.id,
                compound=True,
                main_account_amount=main_amt,
                credited=main_cr,
                reference=reference,
            )
            s.add(t)
            s.flush()
            # Every line is saved before any joins the entry: the library checks a compound
            # entry's balance at each flush, so a half-built entry would be refused.
            items = [
                LineItem(
                    narration=memo or narration,
                    account_id=acc,
                    amount=amt,
                    credited=cr,
                    entity_id=books.ledger_entity.id,
                )
                for acc, amt, cr, memo in rest
            ]
            s.add_all(items)
            s.flush()
            for li in items:
                t.line_items.add(li)
            s.flush()
            record_context(s, t.id, "general", property_id=property_id)
            t.post(s)
            return t.id
    except Refused:
        raise
    except Exception as why:  # the library's and the database's refusals, in words
        words = str(getattr(why, "orig", None) or why).split("\n")[0].strip()
        raise Refused(f"The ledger refused the entry: {words}") from None


@router.post("/journal")
async def post_journal(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            when = day_of(form, "on", "entry date", required=True)
            narration = need(form, "narration", "description of the entry", 240)
            lines = _lines(form, {str(a) for a, _ in _account_options(d, prop["id"])})
        except Refused as why:
            return _new_page(request, d, problem=str(why), f=form, status=422)
    try:
        tid = _post(request, prop["id"], when, narration, lines)
    except Refused as why:
        with team_door(request) as d:
            return _new_page(request, d, problem=str(why), f=form, status=422)
    return go(f"/team/ledger/entry/{tid}", "journal_posted")


@router.post("/journal/{transaction_id:int}/reverse")
async def reverse_journal(request: Request, transaction_id: int):
    """An equal and opposite entry, dated the day given, referring to the one it reverses."""
    with team_door(request) as d:
        form = await form_of(request, d)
        if not d.can("acct.journal", "D"):
            raise HTTPException(403, "Reversing an entry needs the Delete right.")
        prop = _prop(d)
        t = d.row(
            "SELECT t.id, t.narration FROM ledger.transaction t JOIN ledger.posting_context c "
            "ON c.transaction_id = t.id WHERE t.id = :t AND c.property_id = :p "
            "AND c.subledger = 'general' AND t.transaction_type = 'JOURNAL_ENTRY'",
            t=transaction_id,
            p=prop["id"],
        )
        if t is None:
            raise HTTPException(404, "No such manual journal entry here.")
        if d.value("SELECT 1 FROM ledger.transaction WHERE reference = :r",
                   r=f"REV-{transaction_id}"):  # fmt: skip
            raise HTTPException(409, "This entry is already reversed.")
        lines = [
            (r["account_id"], r["amount"], r["side"] == "DEBIT", None)
            for r in d.rows(
                "SELECT l.post_account_id AS account_id, l.amount, l.entry_type::text AS side "
                "FROM ledger.ledger l JOIN ledger.journal_line j ON j.id = l.id "
                "WHERE l.transaction_id = :t ORDER BY l.id",
                t=transaction_id,
            )
        ]
        when = day_of(form, "on", "date") or date.today()
    tid = _post(request, prop["id"], when, f"Reversal of entry {transaction_id}: {t['narration']}",
                lines, reference=f"REV-{transaction_id}")  # fmt: skip
    return go(f"/team/ledger/entry/{tid}", "journal_reversed")


# The chart of accounts ---------------------------------------------------------------------


def _chart_page(request, d, *, problem=None, status=200):
    prop = _prop(d)
    resp = page(
        request,
        "team/chart.html",
        d,
        **_base(d, "ledger"),
        chart=_chart(d, prop["id"]),
        types=ACCOUNT_TYPES,
        type_words=TYPE_WORDS,
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/accounts")
def chart(request: Request):
    with team_door(request) as d:
        return _chart_page(request, d)


@router.post("/accounts")
async def add_account(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            name = need(form, "name", "account name", 120)
            kind = form.get("type") or ""
            if kind not in TYPE_WORDS:
                raise Refused("Choose the account type.")
            if any(a["name"].lower() == name.lower() for a in _chart(d, prop["id"])):
                raise Refused("The chart already has an account by that name.")
        except Refused as why:
            return _chart_page(request, d, problem=str(why), status=422)
    with unit_of_work(request.app.state.ledger) as s:
        books = use_books(s, prop["id"])
        s.add(
            Account(
                name=name,
                account_type=Account.AccountType[kind],
                currency_id=books.currency.id,
                entity_id=books.ledger_entity.id,
            )
        )
        s.flush()
    return go("/team/ledger/accounts", "account_added")


@router.post("/accounts/{account_id:int}/edit")
async def rename_account(request: Request, account_id: int):
    """A team's own account is renamed; an account of the standard chart, or one a lease
    bills to, keeps its name, because postings find it by that name."""
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            acc = next((a for a in _chart(d, prop["id"]) if a["id"] == account_id), None)
            if acc is None:
                raise HTTPException(404, "No such account here.")
            name = need(form, "name", "account name", 120)
            if acc["name"].lower() in {k.lower() for k in STANDARD_CHART} or d.value(
                "SELECT 1 FROM agreement.charge_schedule WHERE lower(ledger_account) = "
                "lower(:n) LIMIT 1",
                n=acc["name"],
            ):
                raise Refused(
                    f"{acc['name']} keeps its name: postings find it by that name. "
                    "Add a new account instead."
                )
            if any(a["name"].lower() == name.lower() for a in _chart(d, prop["id"])):
                raise Refused("The chart already has an account by that name.")
        except Refused as why:
            return _chart_page(request, d, problem=str(why), status=422)
    with unit_of_work(request.app.state.ledger) as s:
        use_books(s, prop["id"])
        a = s.get(Account, account_id)
        a.name = name
        s.flush()
    return go("/team/ledger/accounts", "account_renamed")


# The fixed asset register (decision 0083) ----------------------------------------------------

FLASHES.update({"asset_registered": ("ok", "Asset registered; it depreciates from next month.")})


def _assets_page(request, d, *, problem=None, status=200):
    from upp.capital.service import CLASSES, register_rows

    prop = _prop(d)
    rows = register_rows(d.session, [prop["id"]])
    resp = page(
        request,
        "team/fixed_assets.html",
        d,
        **_base(d, "ledger"),
        assets=rows,
        classes=[(k, v[0]) for k, v in CLASSES.items()],
        lives={k: v[1] for k, v in CLASSES.items()},
        cost_total=sum((r["cost"] for r in rows if r["disposed_on"] is None), Decimal(0)),
        carrying_total=sum((r["carrying"] for r in rows if r["disposed_on"] is None), Decimal(0)),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/fixed-assets")
def fixed_assets(request: Request):
    with team_door(request) as d:
        return _assets_page(request, d)


@router.post("/fixed-assets")
async def register_asset(request: Request):
    """Put an asset on the register; its cost moves out of Capital improvements (where an
    invoice codes it) into its class's account, unless it is already there."""
    from upp.capital import service as capital

    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        if not d.can("acct.journal", "A"):
            raise HTTPException(403)
        try:
            name = need(form, "name", "asset's name", 160)
            cls = form.get("asset_class") or ""
            cost = money_of(form, "cost", "cost", required=True)
            on = day_of(form, "placed_in_service", "date placed in service", required=True)
            years = (form.get("life_years") or "").strip()
            life = int(round(float(years) * 12)) if years else None
            moved = form.get("moved_from") or "Capital improvements"
            if moved not in ("Capital improvements", "already"):
                raise Refused("Choose where the cost sits today.")
        except (Refused, ValueError) as why:
            return _assets_page(request, d, problem=str(why), status=422)
        party = d.party_id
    try:
        capital.register(
            request.app.state.ledger,
            prop["id"],
            name=name,
            asset_class=cls,
            cost=cost,
            placed_in_service=on,
            life_months=life,
            moved_from=None if moved == "already" else moved,
            by_party=party,
        )
    except capital.Refused as why:
        with team_door(request) as d:
            return _assets_page(request, d, problem=str(why), status=422)
    return go("/team/ledger/fixed-assets", "asset_registered")
