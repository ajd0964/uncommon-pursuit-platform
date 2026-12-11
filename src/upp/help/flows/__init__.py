"""Every process chart, in the order the Help index lists them, each step carrying its
sentence from the procedure unit (units.py)."""

from dataclasses import replace

from upp.help.flows import (
    accounting,
    admin,
    comms,
    hospitality,
    leasing,
    payables,
    receivables,
    service,
)
from upp.help.model import part
from upp.help.units import UNITS


def _worded(f):
    words = UNITS[f.key].steps
    return replace(f, steps=tuple(replace(s, does=words.get(s.id, "")) for s in f.steps))


ALL = tuple(
    _worded(f)
    for f in (
        *leasing.FLOWS,
        *receivables.FLOWS,
        *payables.FLOWS,
        *service.FLOWS,
        *accounting.FLOWS,
        *hospitality.FLOWS,
        *comms.FLOWS,
        *admin.FLOWS,
    )
)

BY_KEY = {f.key: f for f in ALL}

GROUPS = tuple(dict.fromkeys(f.group for f in ALL))


# The printed manual sets each chart top to bottom at the 6.5 inch measure, which holds four
# lanes and stands 850 px tall at most. A wider or taller chart prints in parts, cut at a
# stage.
PRINT_PARTS = {
    "invoice-to-payment": (
        part(
            BY_KEY["invoice-to-payment"],
            "invoice-to-payment-1",
            "Invoice To Payment, Stages 1 To 2",
            {"s", "receive", "within", "approve_gm", "approve_p"},
            ("Vendor", "Team Member Who Receives", "General Manager", "Principal"),
            lead_out=("General Manager", "Continues at stage 3"),
        ),
        part(
            BY_KEY["invoice-to-payment"],
            "invoice-to-payment-2",
            "Invoice To Payment, Stages 3 To 7",
            {"enter", "request", "approve_pay", "issue", "settled", "paid", "e"},
            ("Accounts Payable", "Second Approver", "Bank Or Network", "Vendor"),
            lead_in=("Accounts Payable", "Approved at stage 2"),
        ),
    ),
    "service-request": (
        part(
            BY_KEY["service-request"],
            "service-request-1",
            "Service Request, Steps 1 To 5",
            {"s", "report", "clocks", "respond", "assign", "schedule"},
            ("Resident", "Team Member", "Platform"),
            lead_out=("Team Member", "Continues at step 6"),
        ),
        part(
            BY_KEY["service-request"],
            "service-request-2",
            "Service Request, Steps 6 To 7",
            {"work", "resolve", "right", "done", "rec"},
            ("Resident", "Team Member", "Technician Or Vendor"),
            lead_in=("Technician Or Vendor", "Scheduled at step 5"),
        ),
    ),
    "purchase-order": (
        part(
            BY_KEY["purchase-order"],
            "purchase-order-1",
            "Purchase Order, Steps 1 To 3",
            {"s", "create", "submit", "auth", "decide", "declined", "place"},
            ("Maintenance Team", "Approver"),
            lead_out=("Maintenance Team", "Continues at step 4"),
        ),
        part(
            BY_KEY["purchase-order"],
            "purchase-order-2",
            "Purchase Order, Steps 4 To 7",
            {"ship", "receive", "match", "same", "accept", "ap"},
            ("Maintenance Team", "Vendor", "Accounts Payable", "Approver"),
            lead_in=("Maintenance Team", "Placed at step 3"),
        ),
    ),
}


def print_charts(f):
    """The flows the manual prints for one process: the flow itself, or its parts."""
    return PRINT_PARTS.get(f.key, (f,))
