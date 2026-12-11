"""Every process chart, in the order the Help index and the manual list them."""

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

ALL = (
    *leasing.FLOWS,
    *receivables.FLOWS,
    *payables.FLOWS,
    *service.FLOWS,
    *accounting.FLOWS,
    *hospitality.FLOWS,
    *comms.FLOWS,
    *admin.FLOWS,
)

BY_KEY = {f.key: f for f in ALL}

GROUPS = tuple(dict.fromkeys(f.group for f in ALL))
