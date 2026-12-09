"""Autopay (decision 0053): a household's standing authorization to pay its balance each month
from a bank account or card it keeps on file.

Enrollment is the household's own act, in the resident portal: the household chooses the
account or card, whether to pay the full balance or a fixed amount, the most that may ever be
drawn in one month, and the day. It reads the authorization in full and signs it with its
name. The words are kept as signed, with their SHA-256, the time and where it was signed from,
and a copy is emailed (12 CFR 1005.10(b): preauthorized transfers "may be authorized only by a
writing signed or similarly authenticated by the consumer", and the consumer gets a copy). An
authorization is never edited: a change is a new authorization, and the old one is ended.

The household's limit is the range Regulation E lets a payee agree with the consumer, so that
notice is owed only when a draw would fall outside it (1005.10(d)(2)). The platform does more:
a reminder with the amount and the date goes three days before every draw.

Ending is immediate, from the portal or by telling the office (who records it with the reason),
and takes effect for the next draw that has not yet been made. Regulation E lets a bank customer
stop a preauthorized transfer up to three business days before it (1005.10(c)); the platform
does not ask for that notice. Removing the account or card it draws on ends it too.

Autopay is the household's choice and is never a condition of renting, and it carries no fee and
no discount (decision 0053, fair housing: the same terms for every household).

run() makes each month's draws. It is safe to run more than once a day: a month is drawn at most
once (payments.autopay_run is unique by autopay and month). A failed draw is not retried
automatically; the household is told and can pay in the portal.

Rulings held for the owner's veto (decision 0053):
- When the balance is above the household's limit, the limit is drawn and the household is told
  what is still open, rather than drawing nothing.
- One autopay per home, so a home is never drawn twice.
- The pay day is 1 to 28, so it exists in every month.
- A failed draw is tried once a month, as RentPayment does; it is not retried.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from upp.comms.providers import Sender
from upp.payments.notices import notify
from upp.payments.vault import card_facts
from upp.payments.wallet import event, verified_bank
from upp.receivables.service import agreement_balance

RULE_WORDS = {"balance": "The full balance", "fixed": "A fixed amount"}
REMIND_DAYS = 3


class AutopayRefused(ValueError):
    """The autopay cannot be set up or changed as asked; the message says why."""


@dataclass(frozen=True)
class Choice:
    """What the household chose on the set-up screen."""

    token: str
    rule: str
    limit_amount: Decimal
    pay_day: int


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def first_draw(today: date, pay_day: int) -> date:
    """The first date the autopay will draw: this month's pay day if it is still ahead, else
    next month's."""
    this = today.replace(day=pay_day)
    if this > today:
        return this
    nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=pay_day)
    return nxt


def method_for(conn: Connection, token: str, party_id: uuid.UUID, on: date) -> tuple[str, str]:
    """('card' or 'bank', words for the method), if the household may draw on it."""
    if token.startswith("tok_b_"):
        b = verified_bank(conn, token, party_id)
        if b is None:
            raise AutopayRefused("Please choose a bank account that is on file and confirmed.")
        return "bank", f"{b['account_type'].title()} account ending {b['last4']}"
    if token.startswith("tok_v_"):
        c = card_facts(conn, token)
        if c is None or c.removed or c.party_id != party_id:
            raise AutopayRefused("Please choose one of your saved cards.")
        if (c.exp_year, c.exp_month) < (on.year, on.month):
            raise AutopayRefused("That card has expired. Please add the new one.")
        kind = "debit card" if c.funding == "debit" else "card"
        return "card", f"{c.brand} {kind} ending {c.last4}"
    raise AutopayRefused("Please choose a bank account or a saved card.")


def authorization_text(
    *, payee: str, household: str, method_words: str, choice: Choice, starts_on: date
) -> str:
    """The words the household signs. Kept exactly as shown."""
    if choice.rule == "balance":
        what = (
            f"the full balance on my account on that day, up to ${choice.limit_amount:,.2f}. "
            f"If the balance is more than ${choice.limit_amount:,.2f}, only "
            f"${choice.limit_amount:,.2f} will be drawn and you will tell me what is still open"
        )
    else:
        what = (
            f"${choice.limit_amount:,.2f}, or the balance on my account on that day if it is "
            "less. Nothing is drawn when I owe nothing"
        )
    return (
        f"I, {household}, authorize {payee} to draw from my {method_words} on the "
        f"{_ordinal(choice.pay_day)} of each month, starting {starts_on:%B} "
        f"{starts_on.day}, {starts_on.year}: {what}.\n\n"
        "The amount may differ from month to month, but it will never be more than the limit "
        "above. You will email me a reminder with the amount and the date three days before "
        "each draw, and a receipt after it.\n\n"
        "This authorization stays in effect until I end it. I can end it at any time in the "
        "resident portal or by telling the community office, and it will stop before the next "
        "draw that has not yet been made. I can also stop a payment through my bank or card "
        "issuer.\n\n"
        "If a payment is returned or declined, the amount stays open on my account. No fee is "
        "added for a returned or declined autopay, and the draw is not tried again that month.\n\n"
        "Autopay is my choice. It is not a condition of my lease and it does not change my "
        "rent. I will receive a copy of this authorization by email, and it is always in the "
        "resident portal."
    )


def _payee(conn, agreement_id) -> tuple[uuid.UUID, str]:
    row = conn.execute(
        text(
            "SELECT a.property_id, e.legal_name FROM agreement.agreement a "
            "JOIN entity.entity e ON e.id = a.issuing_entity_id WHERE a.id = :a"
        ),
        {"a": agreement_id},
    ).one()
    return row.property_id, row.legal_name


def preview(
    conn: Connection,
    *,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID,
    household: str,
    choice: Choice,
    today: date,
) -> tuple[str, str, date]:
    """(authorization words, method words, first draw) for the household to read before
    signing. Raises AutopayRefused if the choice cannot be accepted."""
    if choice.rule not in RULE_WORDS:
        raise AutopayRefused("Please choose the full balance or a fixed amount.")
    if not 1 <= choice.pay_day <= 28:
        raise AutopayRefused("Please choose a day from the 1st to the 28th.")
    if choice.limit_amount <= 0:
        raise AutopayRefused("Please give the most that may be drawn in a month.")
    _kind, words = method_for(conn, choice.token, party_id, today)
    _prop, payee = _payee(conn, agreement_id)
    starts = first_draw(today, choice.pay_day)
    return (
        authorization_text(
            payee=payee, household=household, method_words=words, choice=choice, starts_on=starts
        ),
        words,
        starts,
    )


def enroll(
    engine: Engine,
    *,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID,
    household: str,
    choice: Choice,
    shown_sha256: str,
    signed_name: str,
    today: date,
    signed_from: str | None = None,
    agent: str | None = None,
    sender: Sender | None = None,
) -> uuid.UUID:
    """Record the household's signed authorization. The words are rebuilt and must be the very
    words the household was shown (by SHA-256), and the name signed must be the household's.
    Any autopay already on the home is ended in the same step, replaced by this one."""
    signed = " ".join((signed_name or "").split())
    if signed.casefold() != " ".join(household.split()).casefold():
        raise AutopayRefused(f"Please type your name as it appears on your lease: {household}.")
    with engine.begin() as conn:
        words, method_words, starts = preview(
            conn,
            agreement_id=agreement_id,
            party_id=party_id,
            household=household,
            choice=choice,
            today=today,
        )
        digest = hashlib.sha256(words.encode()).hexdigest()
        if digest != shown_sha256:
            raise AutopayRefused(
                "The authorization changed since it was shown. Please read it again."
            )
        kind, _ = method_for(conn, choice.token, party_id, today)
        property_id, _payee_name = _payee(conn, agreement_id)
        if kind == "card":
            from upp.payments.merchant import accepts_cards

            if not accepts_cards(conn, property_id):
                raise AutopayRefused("Card payments are not open at your community yet.")
        old = conn.execute(
            text(
                "SELECT id FROM payments.autopay WHERE agreement_id = :a AND status = 'active' "
                "FOR UPDATE"
            ),
            {"a": agreement_id},
        ).scalar()
        if old:
            _end(conn, old, by=household, reason="Replaced by a new authorization")
        autopay_id = conn.execute(
            text(
                "INSERT INTO payments.autopay (property_id, agreement_id, party_id, method_kind, "
                "token, method_words, rule, limit_amount, pay_day, starts_on, "
                "authorization_text, authorization_sha256, signed_name, authorized_from, "
                "authorized_agent) VALUES (:p, :a, :pa, :k, :t, :mw, :r, :l, :d, :s, :w, :h, "
                ":n, :ip, :ua) RETURNING id"
            ),
            {
                "p": property_id,
                "a": agreement_id,
                "pa": party_id,
                "k": kind,
                "t": choice.token,
                "mw": method_words,
                "r": choice.rule,
                "l": choice.limit_amount,
                "d": choice.pay_day,
                "s": starts,
                "w": words,
                "h": digest,
                "n": signed,
                "ip": signed_from,
                "ua": (agent or "")[:300] or None,
            },
        ).scalar_one()
        event(
            conn,
            property_id=property_id,
            party_id=party_id,
            subject="autopay",
            ref=str(autopay_id),
            kind="signed",
            detail=f"{RULE_WORDS[choice.rule]} up to {choice.limit_amount:.2f} on day "
            f"{choice.pay_day}, {method_words}",
        )
        notify(
            conn,
            sender,
            property_id=property_id,
            agreement_id=agreement_id,
            party_id=party_id,
            purpose="legal",
            subject="Your autopay authorization",
            body="Here is your copy of the autopay authorization you signed today.\n\n" + words,
        )
    return autopay_id


def _end(conn, autopay_id, *, by: str, reason: str) -> dict | None:
    row = (
        conn.execute(
            text(
                "UPDATE payments.autopay SET status = 'ended', ended_at = clock_timestamp(), "
                "ended_by = :b, end_reason = :r WHERE id = :i AND status = 'active' RETURNING *"
            ),
            {"b": by, "r": reason, "i": autopay_id},
        )
        .mappings()
        .first()
    )
    if row:
        event(
            conn,
            property_id=row["property_id"],
            party_id=row["party_id"],
            subject="autopay",
            ref=str(autopay_id),
            kind="ended",
            detail=f"{reason} ({by})",
        )
    return dict(row) if row else None


def end(
    engine: Engine,
    autopay_id: uuid.UUID,
    *,
    by: str,
    reason: str,
    party_id: uuid.UUID | None = None,
    sender: Sender | None = None,
) -> bool:
    """End an autopay now. A household may end only its own (party_id given); the office
    records the household's request with the reason."""
    reason = (reason or "").strip()
    if not reason:
        raise AutopayRefused("Please say why the autopay is ending.")
    with engine.begin() as conn:
        if party_id is not None:
            owner = conn.execute(
                text("SELECT party_id FROM payments.autopay WHERE id = :i"), {"i": autopay_id}
            ).scalar()
            if owner != party_id:
                return False
        row = _end(conn, autopay_id, by=by, reason=reason)
        if row:
            notify(
                conn,
                sender,
                property_id=row["property_id"],
                agreement_id=row["agreement_id"],
                party_id=row["party_id"],
                purpose="legal",
                subject="Your autopay has ended",
                body=(
                    f"Your autopay from your {row['method_words']} has ended ({reason.lower()}). "
                    "Nothing more will be drawn. To pay, use the resident portal or the "
                    "community office."
                ),
            )
    return row is not None


def end_for_method(engine: Engine, token: str, reason: str, sender: Sender | None = None) -> int:
    """End every active autopay that draws on a card or account being taken off file."""
    with engine.connect() as conn:
        ids = conn.execute(
            text("SELECT id FROM payments.autopay WHERE token = :t AND status = 'active'"),
            {"t": token},
        ).scalars()
        ids = list(ids)
    for i in ids:
        end(engine, i, by="the platform", reason=reason, sender=sender)
    return len(ids)


def current(conn: Connection, agreement_id: uuid.UUID) -> dict | None:
    row = (
        conn.execute(
            text("SELECT * FROM payments.autopay WHERE agreement_id = :a AND status = 'active'"),
            {"a": agreement_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def history(conn: Connection, agreement_id: uuid.UUID, limit: int = 12) -> list[dict]:
    """The home's autopay draws, newest first."""
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT r.*, a.method_words FROM payments.autopay_run r "
                "JOIN payments.autopay a ON a.id = r.autopay_id WHERE a.agreement_id = :a "
                "ORDER BY r.period DESC, r.at DESC LIMIT :n"
            ),
            {"a": agreement_id, "n": limit},
        ).mappings()
    ]


def next_draw(a: dict, today: date) -> date:
    """The next date this autopay will draw, from today."""
    day = today.replace(day=a["pay_day"])
    when = day if day >= today else first_draw(today, a["pay_day"])
    return max(when, a["starts_on"])


def amount_for(a: dict, balance: Decimal) -> Decimal:
    """What a draw takes: the balance or the fixed amount, never more than the limit and never
    more than is owed."""
    if balance <= 0:
        return Decimal(0)
    return min(balance, a["limit_amount"])


def remind(engine: Engine, *, on: date, sender: Sender | None = None) -> int:
    """Email each household whose draw is three days away: the amount as it stands and the
    date. Sent once per month per autopay."""
    sent = 0
    target = on + timedelta(days=REMIND_DAYS)
    with engine.begin() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT a.* FROM payments.autopay a WHERE a.status = 'active' "
                    "AND a.pay_day = :d AND a.starts_on <= :t AND NOT EXISTS (SELECT 1 FROM "
                    "payments.autopay_notice n WHERE n.autopay_id = a.id AND n.period = :per "
                    "AND n.kind = 'upcoming')"
                ),
                {"d": target.day, "t": target, "per": target.replace(day=1)},
            )
            .mappings()
            .all()
        )
        for a in rows:
            owed = agreement_balance(conn, a["agreement_id"])
            amount = amount_for(a, owed)
            body = (
                f"Your autopay will draw ${amount:,.2f} from your {a['method_words']} on "
                f"{target:%A}, {target:%B} {target.day}."
                if amount > 0
                else f"Your autopay is set for {target:%B} {target.day}. You owe nothing today, "
                "so nothing will be drawn unless a charge is added before then."
            )
            if owed > a["limit_amount"]:
                body += (
                    f" Your balance is ${owed:,.2f}, more than your autopay limit of "
                    f"${a['limit_amount']:,.2f}; the rest will stay open for you to pay."
                )
            mid = notify(
                conn,
                sender,
                property_id=a["property_id"],
                agreement_id=a["agreement_id"],
                party_id=a["party_id"],
                purpose="account",
                subject="Your autopay is coming up",
                body=body + " To change or end your autopay, open the resident portal.",
            )
            conn.execute(
                text(
                    "INSERT INTO payments.autopay_notice (autopay_id, period, kind, message_id) "
                    "VALUES (:a, :p, 'upcoming', :m)"
                ),
                {"a": a["id"], "p": target.replace(day=1), "m": mid},
            )
            sent += 1
    return sent


def run(
    engine: Engine,
    *,
    on: date,
    property_id: uuid.UUID | None = None,
    sender: Sender | None = None,
    processor=None,
) -> list[dict]:
    """Make every draw due by `on` this month that has not been made. Returns one row per
    draw attempted: autopay, outcome, amount."""
    from upp.payments.ach import DebitRefused, debit
    from upp.payments.service import PaymentRefused, charge_card

    period = on.replace(day=1)
    with engine.connect() as conn:
        due = (
            conn.execute(
                text(
                    "SELECT a.* FROM payments.autopay a WHERE a.status = 'active' "
                    "AND a.pay_day <= :d AND a.starts_on <= :on "
                    "AND (CAST(:prop AS uuid) IS NULL OR a.property_id = :prop) "
                    "AND NOT EXISTS (SELECT 1 FROM payments.autopay_run r "
                    "WHERE r.autopay_id = a.id AND r.period = :per) ORDER BY a.authorized_at"
                ),
                {"d": on.day, "on": on, "per": period, "prop": property_id},
            )
            .mappings()
            .all()
        )
    out = []
    for a in due:
        owed = agreement_balance(engine, a["agreement_id"])
        amount = amount_for(a, owed)
        outcome, detail, intent_id, debit_id = "paid", None, None, None
        if amount <= 0:
            outcome, detail = "nothing_owed", "Nothing was owed"
        elif a["method_kind"] == "bank":
            try:
                r = debit(
                    engine,
                    a["agreement_id"],
                    token=a["token"],
                    amount=amount,
                    today=on,
                    party_id=a["party_id"],
                    recurring=True,
                )
                debit_id = r.debit_id
            except DebitRefused as refused:
                outcome, detail = "failed", str(refused)
        else:
            method = "card"
            with engine.connect() as conn:
                facts = card_facts(conn, a["token"])
            if facts is not None and facts.funding == "debit":
                method = "debit_card"
            try:
                r = charge_card(
                    engine,
                    a["agreement_id"],
                    amount=amount,
                    token=a["token"],
                    method=method,
                    received_on=on,
                    party_id=a["party_id"],
                    processor=processor,
                )
                intent_id = r.intent_id
                if r.status != "captured":
                    outcome, detail = "failed", r.decline_reason or "The card was declined"
            except PaymentRefused as refused:
                outcome, detail = "failed", str(refused)
        if outcome == "failed":
            amount = Decimal(0)
        with engine.begin() as conn:
            inserted = conn.execute(
                text(
                    "INSERT INTO payments.autopay_run (autopay_id, property_id, party_id, period, "
                    "run_on, balance, amount, outcome, detail, intent_id, ach_debit_id) VALUES "
                    "(:a, :p, :pa, :per, :on, :b, :amt, :o, :d, :i, :x) "
                    "ON CONFLICT (autopay_id, period) DO NOTHING RETURNING id"
                ),
                {
                    "a": a["id"],
                    "p": a["property_id"],
                    "pa": a["party_id"],
                    "per": period,
                    "on": on,
                    "b": owed,
                    "amt": amount,
                    "o": outcome,
                    "d": detail,
                    "i": intent_id,
                    "x": debit_id,
                },
            ).scalar()
            if inserted is None:
                continue
            if outcome == "paid":
                subject = "Your autopay payment"
                body = (
                    f"We received your autopay payment of ${amount:,.2f} from your "
                    f"{a['method_words']} on {on:%B} {on.day}. Thank you."
                )
                if owed > amount:
                    body += (
                        f" ${owed - amount:,.2f} is still open on your account, because your "
                        "balance was more than your autopay limit."
                    )
            elif outcome == "failed":
                subject = "Your autopay did not go through"
                body = (
                    f"Your autopay from your {a['method_words']} on {on:%B} {on.day} did not go "
                    f"through: {detail.rstrip('.').lower()}. Nothing was added to your account. "
                    "Please pay in the resident portal or with the community office; autopay "
                    "will try again next month."
                )
            else:
                subject = body = None
            if subject:
                notify(
                    conn,
                    sender,
                    property_id=a["property_id"],
                    agreement_id=a["agreement_id"],
                    party_id=a["party_id"],
                    purpose="account",
                    subject=subject,
                    body=body,
                )
        out.append({"autopay_id": a["id"], "outcome": outcome, "amount": amount})
    return out


def enrollments(conn: Connection, property_id: uuid.UUID) -> list[dict]:
    """The community's active autopays, with each one's latest draw."""
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT a.*, concat_ws(' ', coalesce(p.preferred_name, p.given_name), "
                "p.family_name) AS display_name, ag.reference, "
                "(SELECT r.outcome FROM payments.autopay_run r WHERE r.autopay_id = a.id "
                " ORDER BY r.period DESC LIMIT 1) AS last_outcome, "
                "(SELECT r.run_on FROM payments.autopay_run r WHERE r.autopay_id = a.id "
                " ORDER BY r.period DESC LIMIT 1) AS last_run "
                "FROM payments.autopay a JOIN identity.party p ON p.id = a.party_id "
                "JOIN agreement.agreement ag ON ag.id = a.agreement_id "
                "WHERE a.property_id = :p AND a.status = 'active' ORDER BY a.pay_day, "
                "p.family_name"
            ),
            {"p": property_id},
        ).mappings()
    ]


def recent_runs(conn: Connection, property_id: uuid.UUID, limit: int = 50) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT r.*, a.method_words, a.agreement_id, concat_ws(' ', "
                "coalesce(p.preferred_name, p.given_name), p.family_name) AS display_name "
                "FROM payments.autopay_run r JOIN payments.autopay a ON a.id = r.autopay_id "
                "JOIN identity.party p ON p.id = r.party_id WHERE r.property_id = :p "
                "ORDER BY r.outcome = 'failed' DESC, r.at DESC LIMIT :n"
            ),
            {"p": property_id, "n": limit},
        ).mappings()
    ]
