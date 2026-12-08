"""How a household can pay (decision 0031).

The owner's policy (2026-12-08): bank transfer (ACH), credit card and debit card
are preferred, and certified funds (money order, cashier's check) are also accepted; cash
and personal checks are not, so they are offered first wherever a payment is taken or
promised. The resident portal takes the preferred methods online; every other method is
taken at the community office.
"""

from __future__ import annotations

PREFERRED = (
    ("ach", "Bank transfer (ACH)"),
    ("card", "Credit card"),
    ("debit_card", "Debit card"),
)
ALSO_ACCEPTED = (
    ("money_order", "Money order"),
    ("cashiers_check", "Cashier's check"),
)
# Cash and personal checks are not accepted (owner, 2026-12-08). The books keep both words
# for any payment recorded that way before then; no screen offers them and no new payment
# may use them. Certified funds (money order, cashier's check) are accepted.
REFUSED = ("cash", "check")
METHODS = PREFERRED + ALSO_ACCEPTED
WORDS = dict(METHODS) | {
    "cash": "Cash",
    "check": "Personal check",
    "rent_manager": "Carried from Rent Manager",
}


def words(method: str | None) -> str:
    """The method in plain words, for statements and timelines."""
    if not method:
        return ""
    return WORDS.get(method, method.replace("_", " ").capitalize())


def in_sentence(method: str | None) -> str:
    """The method mid-sentence: "paying by credit card", "paying by bank transfer (ACH)"."""
    w = words(method)
    return w[:1].lower() + w[1:] if w else ""
