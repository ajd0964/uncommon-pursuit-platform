"""The connection to whoever authorizes a card: for now a simulated processor, so every path
(approval, decline, capture, void, refund) is built and tested before a real card is seen.

Stage 3 of the design memo replaces SimulatedProcessor with the sponsor acquirer's link; the
rest of the platform talks only to the Processor shape below (decision 0033).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class Authorization:
    approved: bool
    processor_ref: str
    card_brand: str | None = None
    card_last4: str | None = None
    decline_reason: str | None = None


class Processor(Protocol):
    name: str

    def authorize(self, token: str, amount: Decimal, idempotency_key: str) -> Authorization: ...

    def capture(self, processor_ref: str, amount: Decimal) -> bool: ...

    def void(self, processor_ref: str) -> bool: ...

    def refund(self, processor_ref: str, amount: Decimal) -> bool: ...


# Test tokens, in the manner of every processor's sandbox: the token, not the amount, decides.
DECLINES = {
    "tok_decline": "Declined by the card's bank",
    "tok_insufficient": "Not enough funds on the card",
    "tok_expired": "The card has expired",
}
BRANDS = {"visa": "Visa", "mastercard": "Mastercard", "debit": "Visa debit"}


# Vaulted test cards that decline, as processor sandboxes publish them.
DECLINING_CARDS = {
    "4000000000000002": "Declined by the card's bank",
    "4000000000009995": "Not enough funds on the card",
}


class SimulatedProcessor:
    """Approves any token beginning tok_ except the decline tokens above. A token such as
    tok_visa_4242 gives the brand and last four for the receipt. A vaulted card (tok_v_) is
    opened from the vault, as the real link will do, and the declining test cards above
    decline. No money moves."""

    name = "simulated"

    def __init__(self, engine=None):
        self.engine = engine

    def authorize(self, token: str, amount: Decimal, idempotency_key: str) -> Authorization:
        ref = "sim_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        if token.startswith("tok_v_") and self.engine is not None:
            from upp.payments.vault import brand_of, open_card

            pan = open_card(self.engine, token, "authorization")
            if pan in DECLINING_CARDS:
                return Authorization(False, ref, decline_reason=DECLINING_CARDS[pan])
            return Authorization(True, ref, brand_of(pan), pan[-4:])
        if token in DECLINES or not token.startswith("tok_"):
            return Authorization(
                False, ref, decline_reason=DECLINES.get(token, "The card was not recognised")
            )
        parts = token.split("_")
        brand = BRANDS.get(parts[1]) if len(parts) > 1 else None
        last4 = parts[2] if len(parts) > 2 and parts[2].isdigit() and len(parts[2]) == 4 else None
        return Authorization(True, ref, brand or "Card", last4 or "4242")

    def capture(self, processor_ref: str, amount: Decimal) -> bool:
        return True

    def void(self, processor_ref: str) -> bool:
        return True

    def refund(self, processor_ref: str, amount: Decimal) -> bool:
        return True
