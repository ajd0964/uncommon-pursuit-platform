"""Receivables and collections (decisions 0007, 0025, 0026, 0031, 0033, 0034)."""

from upp.help.model import ask, end, flow, start, step

G = "Receivables And Collections"

RENT_RUN = flow(
    "rent-run",
    "Monthly Rent Run",
    G,
    "acct.billing",
    "/team/billing",
    "Once a month the rent run bills every monthly charge line in force at the property. It "
    "is safe to run again: a line already billed for the month is skipped.",
    ("Accounting Team", "Platform"),
    (
        start("s", "Accounting Team", "The month begins"),
        step(
            "run",
            "Accounting Team",
            "Run rent for the property and month",
            "receivables.service:run_rent",
            "Choose the property and the month.",
        ),
        ask("billed", "Platform", "Line already billed this month?"),
        end("skip", "Platform", "Skipped", col=3),
        step(
            "bill",
            "Platform",
            "Bill the line; prorate a partial month by days",
            "receivables.service:prorate",
            "A lease that starts or ends inside the month pays for its days.",
            col=4,
        ),
        end("e", "Accounting Team", "Charges on every ledger", col=5),
    ),
    (
        ("s", "run"),
        ("run", "billed"),
        ("billed", "skip", "Yes"),
        ("billed", "bill", "No"),
        ("bill", "e"),
    ),
    (),
    ("Decision 0007",),
    ("late-fees", "payment-receipt"),
)

LATE_FEES = flow(
    "late-fees",
    "Late Fees",
    G,
    "acct.billing",
    "/team/billing",
    "A late fee is assessed once for each charge the lease's policy covers that is still open "
    "after its due date plus the grace days.",
    ("Accounting Team", "Platform"),
    (
        start("s", "Accounting Team", "Grace days have passed"),
        step(
            "assess",
            "Accounting Team",
            "Assess late fees",
            "receivables.service:assess_late_fees",
            "Run for the property.",
        ),
        ask("open", "Platform", "Still open past due date and grace?"),
        ask("twice", "Platform", "Fee already assessed for this due date?", col=3),
        step("fee", "Platform", "Post one late fee", col=4),
        end("none", "Accounting Team", "No fee", col=4),
        end("posted", "Platform", "Fee on the ledger", col=5),
    ),
    (
        ("s", "assess"),
        ("assess", "open"),
        ("open", "twice", "Yes"),
        ("open", "none", "No"),
        ("twice", "fee", "No"),
        ("twice", "none", "Yes"),
        ("fee", "posted"),
    ),
    ("A late fee is never assessed twice for the same due date.",),
    ("Decision 0007",),
    ("rent-run",),
)

PAYMENT = flow(
    "payment-receipt",
    "Payment Receipt And Application",
    G,
    "residents.collections",
    "/team/balances",
    "A payment is applied to the household's open charges, oldest first. Anything beyond the "
    "open charges stays on the account as a credit.",
    ("Resident", "Team Member", "Platform"),
    (
        start("s", "Resident", "Resident pays"),
        step(
            "record",
            "Team Member",
            "Record the payment",
            "receivables.service:record_payment",
            "Amount, method and date.",
        ),
        step("apply", "Platform", "Apply to open charges, oldest first", col=2),
        ask("more", "Platform", "More than the open charges?"),
        end("credit", "Platform", "The rest stays as a credit", col=4),
        end("e", "Resident", "Balance reduced", col=4),
    ),
    (
        ("s", "record"),
        ("record", "apply"),
        ("apply", "more"),
        ("more", "credit", "Yes"),
        ("more", "e", "No"),
    ),
    (),
    ("Decision 0007",),
    ("card-payment", "promise-to-pay"),
)

CARD = flow(
    "card-payment",
    "Card Payment",
    G,
    "pay.card",
    "/team/card-payments",
    "A card payment is authorized and captured in one step. A decline is recorded and shown, "
    "never hidden; the household can try another card. Settlement deposits are imported and "
    "posted against the card clearing account.",
    ("Resident", "Platform", "Card Processor", "Accounting Team"),
    (
        start("s", "Resident", "Resident pays by card"),
        step(
            "token",
            "Platform",
            "Check the card and seal it",
            "payments.vault:tokenize",
            "The security code is checked, then dropped. Only a token is kept.",
        ),
        step(
            "charge",
            "Platform",
            "Authorize and capture",
            "payments.service:charge_card",
            "One card payment, for an amount above zero.",
        ),
        ask("ok", "Card Processor", "Approved?"),
        end("declined", "Resident", "Declined: shown why, try another card", col=4),
        step("applied", "Platform", "Captured and applied to the balance", col=4),
        step(
            "settle",
            "Accounting Team",
            "Import the settlement deposit",
            "payments.service:import_settlement",
            "One deposit per file: sales, refunds and chargebacks, with fees.",
        ),
        end("e", "Accounting Team", "Settled"),
    ),
    (
        ("s", "token"),
        ("token", "charge"),
        ("charge", "ok"),
        ("ok", "declined", "No"),
        ("ok", "applied", "Yes"),
        ("applied", "settle"),
        ("settle", "e"),
    ),
    (
        "An approved payment that was never captured can be voided.",
        "A refund or a chargeback reopens the household's balance by the same amount, as a returned-payment charge.",
        "A settlement file already imported, or one that deposits nothing, is refused whole.",
        "A card is taken only once the community's merchant onboarding is complete.",
    ),
    ("Decision 0031", "Decision 0033", "Decision 0034"),
    ("payment-receipt",),
)

PROMISE = flow(
    "promise-to-pay",
    "Promise To Pay",
    G,
    "residents.promises",
    "/team/balances",
    "A household's promise to pay records the amount, the day and their words. Whether it was "
    "kept is read from the ledger, never typed in.",
    ("Resident", "Team Member", "Platform"),
    (
        start("s", "Resident", "Household promises to pay"),
        step(
            "record",
            "Team Member",
            "Record the promise",
            "agreement.promise:record",
            "Amount, the day promised (within 45 days), how it was made, and their words.",
        ),
        ask(
            "day",
            "Platform",
            "Paid in full by the day?",
            "agreement.promise:status_of",
            "Payments recorded after the promise, on or before the day, reaching the amount.",
        ),
        end("kept", "Platform", "Kept", col=3),
        end("broken", "Team Member", "Broken: follow up", col=3),
    ),
    (
        ("s", "record"),
        ("record", "day"),
        ("day", "kept", "Yes"),
        ("day", "broken", "No"),
    ),
    (
        "A newer promise recorded while one is open replaces it.",
        "The team can withdraw a promise, with the reason. Withdrawing needs the Delete right.",
    ),
    ("Decision 0026",),
    ("payment-receipt", "legal-matter"),
)

LEGAL = flow(
    "legal-matter",
    "Eviction Matter",
    G,
    "residents.legal",
    "/team/residents",
    "The platform records each step of a legal matter on a lease, in the order Michigan summary "
    "proceedings take, and when it happened. It gives no legal advice and never takes a step on "
    "its own.",
    ("Property Team", "District Court"),
    (
        step(
            "notice",
            "Property Team",
            "Serve notice; open the matter",
            "agreement.legal:open_matter",
            "The reason and the notice served.",
        ),
        step(
            "complaint",
            "Property Team",
            "Complaint filed",
            "agreement.legal:record_step",
            "Each step is recorded in order.",
        ),
        step(
            "hearing",
            "District Court",
            "Hearing set",
            "agreement.legal:record_step",
            "The one step that may be set for a future day.",
        ),
        step(
            "judgment",
            "District Court",
            "Judgment entered",
            "agreement.legal:record_step",
            "Recorded once entered.",
        ),
        step(
            "order_req",
            "Property Team",
            "Order of eviction requested",
            "agreement.legal:record_step",
            "Applied for once the judgment's deadline has passed.",
        ),
        step(
            "order",
            "District Court",
            "Order of eviction issued",
            "agreement.legal:record_step",
            "Recorded once issued.",
        ),
        step(
            "possession",
            "Property Team",
            "Possession returned",
            "agreement.legal:record_step",
            "The last step.",
        ),
        end("e", "Property Team", "Matter closed with its outcome"),
    ),
    (
        ("notice", "complaint"),
        ("complaint", "hearing"),
        ("hearing", "judgment"),
        ("judgment", "order_req"),
        ("order_req", "order"),
        ("order", "possession"),
        ("possession", "e"),
    ),
    (
        "A matter can close at any step with its outcome: paid and dismissed, payment plan, dismissed, moved out, possession returned, or withdrawn.",
        "No step other than a hearing may be dated in the future.",
    ),
    ("Decision 0025",),
    ("promise-to-pay",),
)

FLOWS = (RENT_RUN, LATE_FEES, PAYMENT, CARD, PROMISE, LEGAL)
