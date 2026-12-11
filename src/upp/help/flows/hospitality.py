"""Hospitality and front desk (decisions 0041, 0042, 0076)."""

from upp.help.model import ask, end, flow, start, step

G = "Hospitality And Front Desk"

STAY = flow(
    "hotel-stay",
    "Hotel Stay",
    G,
    "leasing.reservations",
    "/team/stays",
    "A stay is booked against a free room, checked in on its arrival day and checked out when "
    "the guest leaves. Its nightly charges post at check-out.",
    ("Front Desk", "Guest", "Platform"),
    (
        start("s", "Guest", "Guest asks for a room"),
        ask("free", "Platform", "Room free for every night?"),
        step(
            "book",
            "Front Desk",
            "Book the stay",
            "web.team_stays:book_stay",
            col=2,
        ),
        end("other", "Platform", "Choose another room", col=2),
        ask("comes", "Guest", "Guest arrives?", col=3),
        step(
            "cancel",
            "Front Desk",
            "Cancel the booking",
            "web.team_stays:cancel_stay",
            col=4,
        ),
        end("cancelled", "Guest", "Booking cancelled", col=4),
        step(
            "checkin",
            "Front Desk",
            "Check in on the arrival day",
            "web.team_stays:check_in",
            col=5,
        ),
        step(
            "checkout",
            "Front Desk",
            "Check out",
            "web.team_stays:check_out",
        ),
        step(
            "post",
            "Platform",
            "Post the nightly charges",
            "receivables.service:post_stay",
        ),
        end("e", "Guest", "Stay complete"),
    ),
    (
        ("s", "free"),
        ("free", "book", "Yes"),
        ("free", "other", "No"),
        ("book", "comes"),
        ("comes", "cancel", "No"),
        ("cancel", "cancelled"),
        ("comes", "checkin", "Yes"),
        ("checkin", "checkout"),
        ("checkout", "post"),
        ("post", "e"),
    ),
    ("Charges post at check-out until the night audit is built.",),
    ("Decision 0076",),
    ("package-handling", "guest-pass"),
)

PACKAGE = flow(
    "package-handling",
    "Package Handling",
    G,
    "service.frontdesk",
    "/team/front-desk",
    "Every package at the desk is logged and its household told at once. A package still "
    "waiting after 48 hours is followed up once.",
    ("Carrier", "Front Desk", "Household"),
    (
        start("s", "Carrier", "Package arrives"),
        step(
            "log",
            "Front Desk",
            "Log the package",
            "frontdesk.service:log_package",
        ),
        step(
            "tell",
            "Household",
            "Told a package is waiting",
            "frontdesk.service:notify_package",
        ),
        ask("gone", "Front Desk", "Collected within 48 hours?", col=3),
        step(
            "follow",
            "Front Desk",
            "Follow up once",
            "frontdesk.service:follow_up",
            col=4,
        ),
        step(
            "close",
            "Front Desk",
            "Close: picked up, delivered or returned",
            "frontdesk.service:close_package",
            col=5,
        ),
        end("e", "Household", "Package with its owner", col=6),
    ),
    (
        ("s", "log"),
        ("log", "tell"),
        ("tell", "gone"),
        ("gone", "close", "Yes"),
        ("gone", "follow", "No"),
        ("follow", "close"),
        ("close", "e"),
    ),
    ("A household can ask from the portal for a package to be brought up.",),
    ("Decision 0041", "D16"),
    ("guest-pass",),
)

GUEST_PASS = flow(
    "guest-pass",
    "Guest Pass And Visit",
    G,
    "service.frontdesk",
    "/team/front-desk",
    "A household registers its expected guests with a six-digit pass. At the desk a guest "
    "checks in by code or as a walk-up. The household is told and the visit goes on the shift log.",
    ("Household", "Front Desk", "Platform"),
    (
        step(
            "pass",
            "Household",
            "Register a guest pass",
            "frontdesk.service:register_pass",
        ),
        start("arrive", "Front Desk", "Guest arrives at the desk", col=1),
        ask(
            "code",
            "Platform",
            "Pass good today?",
            "frontdesk.service:pass_valid_on",
            col=2,
        ),
        step("walkup", "Front Desk", "Check in as a walk-up for the household", col=3),
        step(
            "checkin",
            "Platform",
            "Check in, tell the household, log the visit",
            "frontdesk.service:check_in",
            col=4,
        ),
        step(
            "checkout",
            "Front Desk",
            "Check out when the guest leaves",
            "frontdesk.service:check_out",
            col=5,
        ),
        end("e", "Front Desk", "Visit closed", col=6),
    ),
    (
        ("pass", "code"),
        ("arrive", "code"),
        ("code", "checkin", "Yes"),
        ("code", "walkup", "No"),
        ("walkup", "checkin"),
        ("checkin", "checkout"),
        ("checkout", "e"),
    ),
    ("A household or the desk can withdraw an open pass.",),
    ("Decision 0041",),
    ("package-handling",),
)

AMENITY = flow(
    "amenity-booking",
    "Amenity Booking And Rental",
    G,
    "service.amenities",
    "/team/amenities",
    "A reservable amenity is booked by the half hour or by the night. A rentable one by the "
    "month. The booking is billed and held on the calendar in one step, and its deposit is "
    "settled once the amenity is checked.",
    ("Resident", "Platform", "Team Member"),
    (
        step(
            "choose",
            "Resident",
            "Choose the amenity and time",
            "amenity.service:window",
        ),
        step(
            "quote",
            "Platform",
            "Quote the fee and deposit",
            "amenity.service:quote",
        ),
        ask("rules", "Platform", "Within the booking rules, unit free?"),
        end("no", "Resident", "Refused, with the reason", col=3),
        step(
            "book",
            "Platform",
            "Book, bill and hold on the calendar",
            "amenity.service:book",
            col=4,
        ),
        ask("starts", "Resident", "Still going ahead?", col=5),
        step(
            "cancel",
            "Platform",
            "Cancel: unit released, deposit credited",
            "amenity.service:cancel",
            col=6,
        ),
        end("cancelled", "Platform", "Cancelled", col=7),
        step("check", "Team Member", "Check the amenity after use", col=6),
        step(
            "settle",
            "Team Member",
            "Settle the deposit",
            "amenity.service:settle_deposit",
            col=7,
        ),
        end("e", "Resident", "Booking complete", col=8),
    ),
    (
        ("choose", "quote"),
        ("quote", "rules"),
        ("rules", "no", "No"),
        ("rules", "book", "Yes"),
        ("book", "starts"),
        ("starts", "cancel", "No"),
        ("cancel", "cancelled"),
        ("starts", "check", "Yes"),
        ("check", "settle"),
        ("settle", "e"),
    ),
    (
        "A monthly rental is ended rather than cancelled once it starts. Any month billed past the end is credited for the days unused.",
        "An amenity open to residents needs no booking.",
    ),
    ("Decision 0042",),
    (),
)

FLOWS = (STAY, PACKAGE, GUEST_PASS, AMENITY)
