"""The two ways a payment run leaves the platform (decision 0047).

Direct ACH: the platform builds a Nacha CCD file (upp.payables.nacha) and hands it to the bank
that originates for the entity (the ODFI). Until an ODFI agreement exists, SimulatedOdfi
accepts the file and no money moves.

A payables network (AvidPay-style): the platform sends the run's payments to the network,
which draws the run's total from the entity's account and pays each vendor by the method the
vendor has with the network: ACH where the vendor is enrolled, otherwise a mailed check.
Public descriptions of such integrations (AvidXchange's AvidPay with ResMan, May 2022, and
with Shelby Financials, October 2026) show the accounting system remaining the system of
record and sending posted payments to the network by API or file. The network's actual API
is not public; NetworkLink is the shape the platform needs, and SimulatedNetwork stands in
until an agreement and its D16 §03 evaluation exist. No contact with any network has been
made (Ara, 2026-12-08: no vendor outreach until the build is complete and deployed).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class NetworkPayment:
    payment_id: str
    vendor_name: str
    vendor_ref: str
    enrolled: bool
    amount: Decimal
    invoices: tuple[str, ...]


@dataclass(frozen=True)
class NetworkResult:
    payment_id: str
    provider_ref: str
    method: str  # ach | virtual_card | check


class OdfiLink(Protocol):
    name: str

    def submit(self, body: str, sha256: str) -> str: ...


class NetworkLink(Protocol):
    name: str

    def submit(self, run_ref: str, payments: list[NetworkPayment]) -> list[NetworkResult]: ...


class SimulatedOdfi:
    """Accepts any well-formed file and returns an acknowledgment number."""

    name = "simulated bank"

    def submit(self, body: str, sha256: str) -> str:
        return "ack_" + sha256[:16]


class SimulatedNetwork:
    """Pays an enrolled vendor by ACH and any other by check, as payables networks describe
    their own service. No money moves."""

    name = "simulated network"

    def submit(self, run_ref: str, payments: list[NetworkPayment]) -> list[NetworkResult]:
        out = []
        for p in payments:
            ref = "net_" + hashlib.sha256(f"{run_ref}:{p.payment_id}".encode()).hexdigest()[:18]
            out.append(NetworkResult(p.payment_id, ref, "ach" if p.enrolled else "check"))
        return out


# Nacha return reason codes the office will meet on vendor credits, in plain words.
RETURN_CODES = {
    "R01": "Not enough funds in the vendor's account",
    "R02": "The vendor's account is closed",
    "R03": "No account, or the account cannot be found",
    "R04": "The account number is not valid",
    "R16": "The vendor's account is frozen",
    "R23": "The vendor refused the payment",
    "R29": "The vendor's bank says the company did not authorize it",
}
# Codes after which the account on file must not be used again until it is replaced.
RETIRES_ACCOUNT = {"R02", "R03", "R04", "R16"}
