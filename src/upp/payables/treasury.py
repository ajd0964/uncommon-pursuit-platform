"""When and how to pay each vendor invoice so the money stays ours as long as it can: never a
late fee, interest or finance charge, an early-pay discount taken when it is worth more than
the cash would earn, and a card only where the vendor takes one with no surcharge and a card
program is connected (decision 0062).

The planner is pure: it reads terms and settings and returns a date, a method and the reason,
so the office can see why each invoice is paid when it is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


# Bank days ------------------------------------------------------------------------------------
# Federal Reserve holidays (federalreserve.gov/aboutthefed/k8.htm, read 2026-12-08): a Sunday
# holiday closes the following Monday; on a Saturday holiday the Reserve Banks are open the
# preceding Friday, so no weekday moves.


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def holidays(year: int) -> set[date]:
    fixed = [
        date(year, 1, 1),
        date(year, 6, 19),
        date(year, 7, 4),
        date(year, 11, 11),
        date(year, 12, 25),
    ]
    out = {d + timedelta(days=1) if d.weekday() == 6 else d for d in fixed}
    out |= {
        _nth(year, 1, 0, 3),  # Birthday of Martin Luther King, Jr.
        _nth(year, 2, 0, 3),  # Washington's Birthday
        _last(year, 5, 0),  # Memorial Day
        _nth(year, 9, 0, 1),  # Labor Day
        _nth(year, 10, 0, 2),  # Columbus Day
        _nth(year, 11, 3, 4),  # Thanksgiving Day
    }
    return out


def bank_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def on_or_before(d: date) -> date:
    """The last bank day on or before `d`: money settles on a bank day, and a due date that
    falls on a weekend or holiday is met by the bank day before it."""
    while not bank_day(d):
        d -= timedelta(days=1)
    return d


# Terms and settings ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Terms:
    net_days: int = 30
    discount_pct: Decimal | None = None
    discount_days: int | None = None
    accepts_card: bool = False
    card_surcharge_pct: Decimal = Decimal("0")


@dataclass(frozen=True)
class Settings:
    cash_yield_pct: Decimal = Decimal("0")
    card_reward_pct: Decimal = Decimal("0")
    card_program: str | None = None


@dataclass(frozen=True)
class Plan:
    pay_on: date
    method: str  # 'ach' or 'card'
    reason: str
    discount_on: date | None = None
    discount: Decimal = Decimal("0")
    late: bool = False


def annualized(discount_pct: Decimal, discount_days: int, net_days: int) -> Decimal:
    """What taking the discount earns, as a yearly rate: d / (1 - d) x 365 / (net - discount
    days). 2/10 net 30 is about 37.2%."""
    d = Decimal(discount_pct) / 100
    span = net_days - discount_days
    if span <= 0 or d <= 0 or d >= 1:
        return Decimal("0")
    return (d / (1 - d) * Decimal(365) / span * 100).quantize(Decimal("0.1"))


def _p(x) -> str:
    """A percent as people write it: 2, 1.5, 37.2."""
    return format(Decimal(x).normalize(), "f")


def _day(d: date) -> str:
    return f"{d:%B} {d.day}"


def method_for(terms: Terms, settings: Settings) -> tuple[str, str]:
    if not settings.card_program:
        return "ach", "ACH: no card program is connected"
    if not terms.accepts_card:
        return "ach", "ACH: the vendor does not take a card"
    if terms.card_surcharge_pct > settings.card_reward_pct:
        return (
            "ach",
            f"ACH: the vendor's {_p(terms.card_surcharge_pct)}% card fee is more than the "
            f"{_p(settings.card_reward_pct)}% card reward",
        )
    if terms.card_surcharge_pct > 0:
        return (
            "ach",
            "ACH: we pay no card surcharge, and the vendor charges "
            f"{_p(terms.card_surcharge_pct)}%",
        )
    return "card", f"Card through {settings.card_program}: earns {_p(settings.card_reward_pct)}%"


def plan(
    *,
    bill_date: date,
    due_on: date,
    amount: Decimal,
    terms: Terms,
    settings: Settings,
    today: date,
) -> Plan:
    """When to pay one invoice and by what. The date is the last bank day that costs nothing:
    the discount date where the discount beats what the cash earns, otherwise the due date."""
    method, why_method = method_for(terms, settings)
    discount_on = None
    if terms.discount_pct and terms.discount_days is not None:
        discount_on = bill_date + timedelta(days=terms.discount_days)
        rate = annualized(terms.discount_pct, terms.discount_days, terms.net_days)
        last = on_or_before(discount_on)
        if rate > settings.cash_yield_pct and last >= today:
            disc = (Decimal(amount) * Decimal(terms.discount_pct) / 100).quantize(
                CENT, ROUND_HALF_UP
            )
            return Plan(
                pay_on=last,
                method=method,
                reason=(
                    f"Take the {_p(terms.discount_pct)}% discount by {_day(discount_on)}: worth "
                    f"{_p(rate)}% a year against {_p(settings.cash_yield_pct)}% on cash. "
                    f"{why_method}"
                ),
                discount_on=discount_on,
                discount=disc,
            )
    pay_on = on_or_before(due_on)
    if pay_on < today:
        return Plan(
            pay_on=today,
            method=method,
            reason=f"Past due since {_day(due_on)}: pay now. {why_method}",
            discount_on=discount_on,
            late=True,
        )
    shift = "" if pay_on == due_on else f" ({_day(due_on)} is not a bank day)"
    return Plan(
        pay_on=pay_on,
        method=method,
        reason=f"Pay on the last fee-free day, {_day(pay_on)}{shift}. {why_method}",
        discount_on=discount_on,
    )


def discount_if_paid(
    *, bill_date: date, amount: Decimal, terms: Terms, settings: Settings, pay_on: date
) -> Decimal:
    """The discount a payment settling on `pay_on` earns: none after the discount date, and
    none where the discount is worth less than the cash would earn."""
    if not terms.discount_pct or terms.discount_days is None:
        return Decimal("0")
    if pay_on > bill_date + timedelta(days=terms.discount_days):
        return Decimal("0")
    rate = annualized(terms.discount_pct, terms.discount_days, terms.net_days)
    if rate <= settings.cash_yield_pct:
        return Decimal("0")
    return (Decimal(amount) * Decimal(terms.discount_pct) / 100).quantize(CENT, ROUND_HALF_UP)
