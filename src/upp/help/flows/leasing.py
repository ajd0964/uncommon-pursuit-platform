"""Leasing and residency (decisions 0006, 0007, 0011, 0024, 0053, 0076)."""

from upp.help.model import ask, end, flow, start, step

G = "Leasing And Residency"

PROSPECT = flow(
    "prospect-to-lease",
    "Prospect To Lease",
    G,
    "leasing.prospects",
    "/team/prospects",
    "Every inquiry becomes a prospect with a stage: new, contacted, touring, applied, then leased "
    "or lost. Each contact is logged on the prospect's record.",
    ("Prospect", "Leasing Team", "Platform"),
    (
        start("s", "Prospect", "Inquiry arrives"),
        step(
            "add",
            "Leasing Team",
            "Add the prospect",
            "web.team_prospects:add_prospect",
        ),
        step(
            "log",
            "Leasing Team",
            "Log each call, email, text or tour",
            "web.team_prospects:log_activity",
        ),
        step("first", "Platform", "First contact moves New to Contacted, a tour to Touring", col=3),
        ask("go", "Leasing Team", "Going ahead?", col=4),
        step(
            "lost",
            "Platform",
            "Mark lost, with the reason",
            "web.team_prospects:mark_lost",
            col=5,
        ),
        step(
            "stage",
            "Leasing Team",
            "Move to Applied",
            "web.team_prospects:move_stage",
            col=5,
        ),
        step(
            "lease",
            "Leasing Team",
            "Create the household and lease from the prospect",
            "web.team_households:add_household",
        ),
        end("e", "Leasing Team", "Lease Creation And Signing"),
        end("gone", "Platform", "Lost, reason kept", col=6),
    ),
    (
        ("s", "add"),
        ("add", "log"),
        ("log", "first"),
        ("first", "go"),
        ("go", "lost", "No"),
        ("lost", "gone"),
        ("go", "stage", "Yes"),
        ("stage", "lease"),
        ("lease", "e"),
    ),
    ("A lost prospect can be reopened by moving its stage.",),
    ("Decision 0076",),
    ("lease-signing",),
)

LEASE = flow(
    "lease-signing",
    "Lease Creation And Signing",
    G,
    "leasing.leases",
    "/team/households/new",
    "A lease is drafted with its unit held on the calendar, sent to every lessee, and signed "
    "from a phone. It becomes active the moment the last lessee signs.",
    ("Leasing Team", "Lessee", "Platform"),
    (
        step(
            "draft",
            "Leasing Team",
            "Create the household and draft lease",
            "agreement.service:create_agreement",
        ),
        step(
            "charges",
            "Leasing Team",
            "Add rent and charges",
            "agreement.service:add_charge",
        ),
        step(
            "send",
            "Leasing Team",
            "Send the lease for signature",
            "agreement.signing:send_lease",
        ),
        step(
            "sign",
            "Lessee",
            "Read and sign from a phone",
            "agreement.signing:sign_lease",
        ),
        ask("all", "Platform", "Every lessee signed?"),
        step(
            "active",
            "Platform",
            "Activate the lease",
            "agreement.service:activate",
            col=5,
        ),
        step(
            "welcome",
            "Leasing Team",
            "Welcome call or email",
            "agreement.signing:record_welcome_moment",
        ),
        end("e", "Leasing Team", "Move-In"),
    ),
    (
        ("draft", "charges"),
        ("charges", "send"),
        ("send", "sign"),
        ("sign", "all"),
        ("all", "sign", "No"),
        ("all", "active", "Yes"),
        ("active", "welcome"),
        ("welcome", "e"),
    ),
    (
        "Once anyone has signed a version, it can no longer change.",
        "A lessee who opens a version that changed while they read it is asked to review the current one.",
        "Anyone who does not want to sign electronically can ask for paper.",
    ),
    ("Decision 0006", "Decision 0011", "D03"),
    ("prospect-to-lease", "move-in"),
)

MOVE_IN = flow(
    "move-in",
    "Move-In",
    G,
    "service.punch",
    "/team/requests",
    "The home is made ready on a punch list due 48 hours before move-in day. Keys are handed "
    "over, and the move-in recorded, only when the list is 100% complete.",
    ("Team Member", "Platform", "Resident"),
    (
        step(
            "plan",
            "Team Member",
            "Plan the move-in punch list",
            "service.service:plan_punch_list",
        ),
        step(
            "mark",
            "Team Member",
            "Work the list item by item",
            "service.punch:mark",
        ),
        ask("full", "Platform", "Punch list 100% complete?"),
        step(
            "keys",
            "Team Member",
            "Hand over the keys",
            "service.punch:hand_over_keys",
            col=3,
        ),
        end("e", "Resident", "Home", col=4),
    ),
    (
        ("plan", "mark"),
        ("mark", "full"),
        ("full", "mark", "No"),
        ("full", "keys", "Yes"),
        ("keys", "e"),
    ),
    ("The database refuses the move-in while any item is open.",),
    ("Decision 0024", "D02 §06"),
    ("lease-signing", "security-deposit"),
)

RENEWAL = flow(
    "renewal",
    "Renewal",
    G,
    "leasing.renewals",
    "/team/residents",
    "Each term's renewal is opened with outreach and decision dates set by the renewal "
    "standard. A renewal is a new version of the same lease, signed like the original.",
    ("Team Member", "Resident", "Platform"),
    (
        step(
            "open",
            "Team Member",
            "Open the renewal",
            "agreement.service:schedule_renewal",
        ),
        step("reach", "Team Member", "Reach out by the outreach date"),
        ask("renews", "Resident", "Renewing?"),
        step(
            "version",
            "Platform",
            "Add the renewal version",
            "agreement.service:renew",
            col=3,
        ),
        end("sign", "Resident", "Signed as in Lease Signing", col=4),
        end("out", "Resident", "Notice And Move-Out", col=3),
    ),
    (
        ("open", "reach"),
        ("reach", "renews"),
        ("renews", "version", "Yes"),
        ("renews", "out", "No"),
        ("version", "sign"),
    ),
    (),
    ("D02 §06",),
    ("lease-signing", "move-out"),
)

MOVE_OUT = flow(
    "move-out",
    "Notice And Move-Out",
    G,
    "leasing.moves",
    "/team/residents",
    "Notice sets the date the move-out guide is owed. At move-out the calendar is released, "
    "every charge closes and the lease ends. The inspection feeds the deposit settlement.",
    ("Resident", "Team Member", "Platform"),
    (
        start("s", "Resident", "Resident gives notice"),
        step(
            "notice",
            "Team Member",
            "Record the notice",
            "agreement.service:give_notice",
        ),
        step(
            "pre",
            "Team Member",
            "Pre-move-out inspection",
            "service.service:complete_inspection",
        ),
        step(
            "out",
            "Team Member",
            "Record the move-out",
            "agreement.service:record_move_out",
        ),
        step("close", "Platform", "Release the unit, close charges, end lease", col=4),
        step(
            "inspect",
            "Team Member",
            "Move-out inspection",
            "service.service:complete_inspection",
            col=5,
        ),
        end("e", "Team Member", "Security Deposit settlement"),
    ),
    (
        ("s", "notice"),
        ("notice", "pre"),
        ("pre", "out"),
        ("out", "close"),
        ("close", "inspect"),
        ("inspect", "e"),
    ),
    (),
    ("Decision 0006", "D05 §04"),
    ("security-deposit", "renewal"),
)

DEPOSIT = flow(
    "security-deposit",
    "Security Deposit",
    G,
    "acct.deposits",
    "/team/residents",
    "A deposit is held in trust from the day it is received. At move-out every deduction "
    "carries its basis, and the statement goes out by the earlier of the canon's and the law's "
    "deadline.",
    ("Team Member", "Platform", "Resident"),
    (
        step(
            "receive",
            "Team Member",
            "Receive the deposit into trust",
            "receivables.service:receive_deposit",
        ),
        step(
            "dates",
            "Platform",
            "Set the statement deadline and last day to return",
            "receivables.service:deposit_deadlines",
        ),
        step("deduct", "Team Member", "Itemize deductions, each with its basis"),
        ask("over", "Platform", "Deductions more than the deposit?"),
        step("bill", "Team Member", "Bill the balance to the resident", col=4),
        step(
            "settle",
            "Platform",
            "Settle: apply rent owed, refund the rest",
            "receivables.service:settle_deposit",
            col=5,
        ),
        end("e", "Resident", "Statement and refund by the deadline"),
    ),
    (
        ("receive", "dates"),
        ("dates", "deduct"),
        ("deduct", "over"),
        ("over", "bill", "Yes"),
        ("over", "settle", "No"),
        ("bill", "settle"),
        ("settle", "e"),
    ),
    (
        "A deposit is settled once. Any balance above the deposit is billed to the resident, never taken from the deposit.",
    ),
    ("Decision 0007", "D05", "MCL 554.602"),
    ("move-out",),
)

FAIR_HOUSING_REQUEST = flow(
    "fair-housing-request",
    "Accommodation Request",
    G,
    "compliance.accommodations",
    "/team/fair-housing",
    "A request for an accommodation, a modification or an assistance animal is written down "
    "at once in the person's words, in any form it was made. The Principal decides. A denial "
    "follows the interactive discussion and counsel's review.",
    ("Resident Or Applicant", "Team Member", "Counsel", "Principal"),
    (
        start("s", "Resident Or Applicant", "Request made, in any form"),
        step(
            "record",
            "Team Member",
            "Write it down at once, in their words",
            "fairhousing.service:record_request",
        ),
        step(
            "counsel",
            "Counsel",
            "Counsel told",
            "fairhousing.service:step",
        ),
        step(
            "verify",
            "Team Member",
            "Ask for verification, and record it",
            "fairhousing.service:step",
        ),
        step(
            "talk",
            "Team Member",
            "The interactive discussion",
            "fairhousing.service:step",
        ),
        ask(
            "decide",
            "Principal",
            "Principal's decision?",
            "fairhousing.service:decide",
        ),
        end("grant", "Principal", "Granted", col=6),
        end("alt", "Resident Or Applicant", "Need met another way", col=6),
        step(
            "review",
            "Counsel",
            "Counsel reviews the denial",
            "fairhousing.service:step",
            col=6,
        ),
        end("deny", "Counsel", "Denied on a lawful ground", col=7),
    ),
    (
        ("s", "record"),
        ("record", "counsel"),
        ("counsel", "verify"),
        ("verify", "talk"),
        ("talk", "decide"),
        ("decide", "grant", "Grant"),
        ("decide", "alt", "Another way"),
        ("decide", "review", "Deny"),
        ("review", "deny"),
    ),
    (
        "A denial names one of the lawful grounds and is written as the person will read it.",
        "An assistance animal carries no pet rent, fee or deposit and stands on its granted request.",
        "A decided request stays decided. Anything new is a new request.",
        "Residents can make a request from the portal as well.",
    ),
    ("Decision 0053", "Joint Statement Q7, Q12", "D02", "D04"),
    ("wording-check",),
)

WORDING = flow(
    "wording-check",
    "Fair Housing Wording Check",
    G,
    "compliance.fair_housing",
    "/team/fair-housing",
    "Words the team sends from the console are read for fair housing wording before they go. "
    "Held words are not sent. Flagged words are logged and shown to the sender.",
    ("Team Member", "Platform"),
    (
        step("write", "Team Member", "Write the words to send"),
        step(
            "check",
            "Platform",
            "Read the words before publishing",
            "fairhousing.service:guard",
        ),
        ask("held", "Platform", "Held words?"),
        end("stop", "Team Member", "Not sent: rewrite", col=3),
        ask("flag", "Platform", "Flagged words?", col=4),
        step("review", "Team Member", "Review the flag, then send or rewrite", col=5),
        end("sent", "Platform", "Sent", col=6),
    ),
    (
        ("write", "check"),
        ("check", "held"),
        ("held", "stop", "Yes"),
        ("held", "flag", "No"),
        ("flag", "review", "Yes"),
        ("flag", "sent", "No"),
        ("review", "sent"),
    ),
    ("Every check that holds or flags is kept in the wording log.",),
    ("Decision 0053",),
    ("fair-housing-request",),
)

FLOWS = (PROSPECT, LEASE, MOVE_IN, RENEWAL, MOVE_OUT, DEPOSIT, FAIR_HOUSING_REQUEST, WORDING)
