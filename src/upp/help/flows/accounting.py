"""Accounting and close (decisions 0002, 0009, 0057, 0060)."""

from upp.help.model import ask, end, flow, start, step

G = "Accounting And Close"

JOURNAL_ENTRY = flow(
    "journal-entry",
    "Journal Entry",
    G,
    "acct.journal",
    "/team/ledger/journal",
    "A manual journal entry posts only when its debits equal its credits. It is never edited "
    "or erased after posting: a mistake is put right by reversing it.",
    ("Accounting Team", "Platform"),
    (
        start("s", "Accounting Team", "An entry is needed"),
        step(
            "draft",
            "Accounting Team",
            "Write the entry: date, narration, lines",
            "web.team_journal:new_journal",
        ),
        ask(
            "balanced",
            "Platform",
            "Two or more lines, debits equal credits?",
            "web.team_journal:post_journal",
        ),
        step(
            "post",
            "Platform",
            "Post to the ledger and its chain",
            "ledger.books:post",
        ),
        ask("wrong", "Accounting Team", "Found to be wrong later?", col=4),
        step(
            "reverse",
            "Accounting Team",
            "Reverse the entry",
            "web.team_journal:reverse_journal",
        ),
        end("e", "Accounting Team", "Entry stands on the record", col=6),
    ),
    (
        ("s", "draft"),
        ("draft", "balanced"),
        ("balanced", "draft", "No"),
        ("balanced", "post", "Yes"),
        ("post", "wrong"),
        ("wrong", "reverse", "Yes"),
        ("wrong", "e", "No"),
        ("reverse", "e"),
    ),
    (
        "Nothing in the ledger is erased. A reversal is a new entry that names the one it reverses.",
        "A soft-closed month takes only close adjustments, and a locked month takes nothing.",
    ),
    ("Decision 0002", "Decision 0076"),
    ("month-end-close",),
)

BANK_REC = flow(
    "bank-reconciliation",
    "Bank Reconciliation",
    G,
    "acct.close",
    "/team/close",
    "The bank's statement is matched line by line to the books. A reconciliation is complete "
    "only when it ties to the cent. The database refuses anything else.",
    ("Accounting Team", "Platform", "Close Steward (AI)"),
    (
        step(
            "import",
            "Accounting Team",
            "Import the bank file (OFX or CSV)",
            "banking.reconcile:import_statement",
        ),
        step(
            "auto",
            "Platform",
            "Match what needs no judgment",
            "banking.reconcile:auto_match",
        ),
        step(
            "propose",
            "Close Steward (AI)",
            "Propose matches for the rest",
            "close.assist:propose_matches",
        ),
        ask("left", "Accounting Team", "Lines still unmatched?", col=3),
        step(
            "match",
            "Accounting Team",
            "Accept a proposal, match by hand, or book a bank charge",
            "close.assist:accept_match",
        ),
        step(
            "rec",
            "Platform",
            "Compute the reconciliation",
            "banking.reconcile:reconcile",
            col=5,
        ),
        ask("ties", "Platform", "Ties to the cent?"),
        step(
            "complete",
            "Accounting Team",
            "Complete the reconciliation",
            "banking.reconcile:complete_reconciliation",
            col=7,
        ),
        end("done", "Accounting Team", "Reconciled", col=8),
    ),
    (
        ("import", "auto"),
        ("auto", "propose"),
        ("propose", "left"),
        ("left", "match", "Yes"),
        ("left", "rec", "No"),
        ("match", "rec"),
        ("rec", "ties"),
        ("ties", "match", "No"),
        ("ties", "complete", "Yes"),
        ("complete", "done"),
    ),
    (
        "A bank charge not yet in the books is booked and cleared in one step.",
        "The Close Steward proposes. Only a person accepts. A discarded proposal changes nothing but the record.",
        "Task M03 of the month-end close is done when every bank account reconciles through month end at a zero difference.",
    ),
    ("Decision 0009", "Decision 0060", "AI register A25"),
    ("month-end-close",),
)

MONTH_END = flow(
    "month-end-close",
    "Month-End Close",
    G,
    "acct.close",
    "/team/close",
    "Twelve tasks close a month: cutoff, reconciliations, review and the close package. The "
    "Close Steward prepares the workpapers. A person reviews and signs off each one, and a "
    "person certifies and locks the month. Agents never post.",
    ("Close Steward (AI)", "Accounting Team", "Certifier"),
    (
        start("s", "Accounting Team", "The month ends"),
        step(
            "open",
            "Accounting Team",
            "Open the close run",
            "close.service:open_run",
        ),
        step(
            "soft",
            "Accounting Team",
            "Soft close the month (M02)",
            "close.service:soft_close",
        ),
        step(
            "prepare",
            "Close Steward (AI)",
            "Prepare every task's workpaper",
            "close.service:prepare_all",
        ),
        ask("right", "Accounting Team", "Workpaper right?", col=4),
        step(
            "adjust",
            "Accounting Team",
            "Return the task and post the adjustment",
            "close.service:post_adjustment",
            col=3,
        ),
        step(
            "signoff",
            "Accounting Team",
            "Sign off the task",
            "close.service:sign_off",
            col=5,
        ),
        ask("all", "Accounting Team", "Every task signed off?"),
        step(
            "certify",
            "Certifier",
            "Certify the close",
            "close.service:certify",
        ),
        end("e", "Certifier", "Month locked"),
    ),
    (
        ("s", "open"),
        ("open", "soft"),
        ("soft", "prepare"),
        ("prepare", "right"),
        ("right", "adjust", "No"),
        ("adjust", "prepare"),
        ("right", "signoff", "Yes"),
        ("signoff", "all"),
        ("all", "right", "No"),
        ("all", "certify", "Yes"),
        ("certify", "e"),
    ),
    (
        "A task that does not apply this period is marked not applicable with a reason. A person's own act never is.",
        "Flux flags every line over 10% and $1,000 against last month or last year.",
        "A locked month is reopened only with a reason, and the reopening is on the record.",
        "Certifying and locking needs the Certify And Lock A Month right.",
    ),
    ("Decision 0057", "D06 §06", "D17 §14"),
    ("bank-reconciliation", "close-proposals", "year-end-close"),
)

YEAR_END = flow(
    "year-end-close",
    "Year-End Close",
    G,
    "acct.year_end",
    "/team/close",
    "The year closes once all twelve months are certified. The Close Steward prepares the "
    "year's tasks, a person signs each off, and the Principal certifies the year, which closes "
    "the fiscal year in the ledger.",
    ("Close Steward (AI)", "Accounting Team", "Principal"),
    (
        start("s", "Accounting Team", "Fiscal year ends"),
        ask("twelve", "Accounting Team", "Twelve months certified (Y01)?"),
        end("wait", "Accounting Team", "Close each open month first", col=2),
        step(
            "open",
            "Accounting Team",
            "Open the year-end run",
            "close.service:open_run",
            col=3,
        ),
        step(
            "prepare",
            "Close Steward (AI)",
            "Prepare Y02 to Y06",
            "close.service:prepare_all",
        ),
        step(
            "signoff",
            "Accounting Team",
            "Review and sign off each task",
            "close.service:sign_off",
        ),
        step(
            "certify",
            "Principal",
            "Certify the year",
            "close.service:certify",
        ),
        end("e", "Principal", "Fiscal year closed"),
    ),
    (
        ("s", "twelve"),
        ("twelve", "wait", "No"),
        ("twelve", "open", "Yes"),
        ("open", "prepare"),
        ("prepare", "signoff"),
        ("signoff", "certify"),
        ("certify", "e"),
    ),
    (
        "Only the Principal reopens a closed year, and says why.",
        "Information returns list every vendor paid at or above the federal threshold for the year.",
    ),
    ("Decision 0057", "D02 §25", "D17 §14"),
    ("month-end-close",),
)

CLOSE_PROPOSALS = flow(
    "close-proposals",
    "Close Steward Proposals",
    G,
    "acct.close",
    "/team/close",
    "During the close, the Close Steward proposes bank matches and drafts explanations of "
    "flagged variances. Nothing it proposes counts until a person accepts it.",
    ("Close Steward (AI)", "Accounting Team"),
    (
        step(
            "propose",
            "Close Steward (AI)",
            "Propose matches for unmatched bank lines",
            "close.assist:propose_matches",
        ),
        step(
            "draft",
            "Close Steward (AI)",
            "Draft explanations of flagged flux lines",
            "close.assist:draft_explanations",
        ),
        ask("decide", "Accounting Team", "Accept, edit or discard?"),
        step(
            "use",
            "Accounting Team",
            "It becomes the person's match or explanation",
            "close.assist:use_explanation",
            col=4,
        ),
        end("discard", "Close Steward (AI)", "Discarded, nothing changes", col=3),
        end("e", "Accounting Team", "Task goes on to sign-off", col=5),
    ),
    (
        ("propose", "draft"),
        ("draft", "decide"),
        ("decide", "use", "Accept"),
        ("decide", "discard", "Discard"),
        ("use", "e"),
    ),
    (
        "Agents never post to the ledger.",
        "A discarded proposal changes nothing but the record of the proposal.",
    ),
    ("Decision 0060", "AI register A25, A27", "D24 §11"),
    ("month-end-close", "bank-reconciliation"),
)

FLOWS = (JOURNAL_ENTRY, BANK_REC, MONTH_END, YEAR_END, CLOSE_PROPOSALS)
