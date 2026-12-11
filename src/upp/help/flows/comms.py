"""Resident engagement and communications (decisions 0032, 0036, 0039, 0045, 0047, 0052, 0055)."""

from upp.help.model import ask, end, flow, start, step

G = "Resident Engagement And Communications"

SURVEY = flow(
    "survey",
    "Survey",
    G,
    "insight.surveys",
    "/team/surveys",
    "Surveys go out for a reason (a move-in, a resolved request, a renewal, a quarter). An "
    "answer below the standard opens a recovery follow-up owed within 24 hours; a delighted "
    "answer asks the team member who cared for the person to invite a review personally.",
    ("Team Member", "Platform", "Resident"),
    (
        step(
            "draft",
            "Team Member",
            "Draft the survey and its questions",
            "survey.service:new_survey",
            "Or adopt the standard set for the property.",
        ),
        step(
            "publish",
            "Team Member",
            "Publish it",
            "survey.service:publish",
            "A survey needs at least one question. A triggered kind replaces the one live before it.",
        ),
        step(
            "invite",
            "Platform",
            "Invite each person when their reason comes due",
            "survey.service:run_due",
            "By the channel each person allows, once per person, reason and subject.",
        ),
        step(
            "answer",
            "Resident",
            "Answer from the link or the portal",
            "survey.service:submit_link",
            "A response is recorded once and never changes.",
        ),
        ask("score", "Platform", "Below the standard?"),
        step(
            "recovery",
            "Team Member",
            "Recovery follow-up within 24 hours",
            "survey.service:close_follow_up",
            "Note what you did, in a sentence, and the outcome.",
            col=5,
        ),
        ask("delight", "Platform", "Delighted, nothing open?", col=5),
        step("invite_review", "Team Member", "Invite a review in person or by phone", col=6),
        end("e", "Platform", "Response counted in the scores", col=7),
    ),
    (
        ("draft", "publish"),
        ("publish", "invite"),
        ("invite", "answer"),
        ("answer", "score"),
        ("score", "recovery", "Yes"),
        ("score", "delight", "No"),
        ("delight", "invite_review", "Yes"),
        ("delight", "e", "No"),
        ("recovery", "e"),
        ("invite_review", "e"),
    ),
    (
        "The platform never sends an invitation to review. A person asks, personally.",
        "Surveys are a purpose a person can opt out of, by channel.",
    ),
    ("Decision 0039", "D13 §03", "D04 §15"),
    ("service-recovery",),
)

POLL = flow(
    "poll",
    "Poll",
    G,
    "insight.polls",
    "/team/polls",
    "A poll asks one question of residents or the team. People answer at a link or by "
    "replying to the text with a number; results are shown to respondents only once no single "
    "answer can stand out.",
    ("Team Member", "Platform", "Resident"),
    (
        step(
            "draft",
            "Team Member",
            "Write the question and choices",
            "survey.poll:save_draft",
            "Nothing is sent from a draft.",
        ),
        step(
            "send",
            "Team Member",
            "Send the poll",
            "survey.poll:send_poll",
            "To the audience chosen, by text, email and the portal.",
        ),
        step(
            "answer",
            "Resident",
            "Answer at the link or reply with a number",
            "survey.poll:answer_by_text",
            "A reply of one number answers the person's open poll.",
        ),
        step(
            "tally",
            "Platform",
            "Count the answers live",
            "survey.poll:tally",
            "Respondents see the count once enough have answered.",
        ),
        step(
            "close",
            "Team Member",
            "Close the poll",
            "survey.poll:close",
            "No more answers; the answers stay.",
        ),
        end("e", "Team Member", "Results stand"),
    ),
    (
        ("draft", "send"),
        ("send", "answer"),
        ("answer", "tally"),
        ("tally", "close"),
        ("close", "e"),
    ),
    ("Answering a poll the team was asked is open to every team member.",),
    ("Decision 0045",),
    ("survey",),
)

BROADCAST = flow(
    "broadcast",
    "Broadcast Message",
    G,
    "comms.broadcasts",
    "/team/broadcasts",
    "One message to many households: every household, those that owe, one street, or listed "
    "home sites. Each person gets their own copy on their household's record, and each "
    "person's opt-outs apply.",
    ("Team Member", "Platform", "Residents"),
    (
        step(
            "pick",
            "Team Member",
            "Choose the audience, channel and purpose",
            "comms.broadcast:audience",
            "Every household, households that owe, one street, or listed sites.",
        ),
        step(
            "preview",
            "Platform",
            "Preview who it reaches, and why not the rest",
            "comms.broadcast:preview",
            "Opt-outs and missing contacts are named.",
        ),
        step(
            "words",
            "Platform",
            "Fair housing wording check",
            "fairhousing.service:guard",
            "Held words are not sent.",
        ),
        step(
            "send",
            "Team Member",
            "Send",
            "comms.broadcast:send_broadcast",
            "Each person on each lease receives their own copy.",
        ),
        end("e", "Residents", "Each copy on the household's record"),
    ),
    (("pick", "preview"), ("preview", "words"), ("words", "send"), ("send", "e")),
    (),
    ("Decision 0032", "Decision 0053"),
    ("wording-check",),
)

CALL = flow(
    "recorded-call",
    "Recorded Call",
    G,
    "comms.calls",
    "/team/calls",
    "Every call through the platform is recorded after the same notice to every caller, and "
    "transcribed on the platform's own servers. The call is filed on the record of the person "
    "called.",
    ("Team Member", "Platform", "Caller"),
    (
        step(
            "place",
            "Team Member",
            "Place the call from the record",
            "comms.calls:place_call",
            "Rings the team member's phone, then the person.",
        ),
        step("notice", "Platform", "Play the recording notice to everyone", col=1),
        ask("stop", "Caller", "Asks not to be recorded?", col=2),
        step(
            "halt",
            "Platform",
            "Stop recording; keep the request",
            "comms.calls:stop_recording",
            "What was recorded before the request stays.",
            col=3,
        ),
        step(
            "transcribe",
            "Platform",
            "Transcribe the recording",
            "comms.calls:transcribe",
            "On the platform's own servers. A failure leaves it waiting for words.",
            col=4,
        ),
        step(
            "file",
            "Team Member",
            "File the call on the record",
            "comms.calls:file_call",
            "A resident's, vendor's or prospect's record. A new caller can be kept as a prospect.",
            col=5,
        ),
        end("e", "Team Member", "Call and words on the record"),
    ),
    (
        ("place", "notice"),
        ("notice", "stop"),
        ("stop", "halt", "Yes"),
        ("stop", "transcribe", "No"),
        ("halt", "transcribe"),
        ("transcribe", "file"),
        ("file", "e"),
    ),
    (
        "A team member may type or correct the words; every version is kept.",
        "A call made on a personal phone can be noted by hand and its recording uploaded later.",
        "Until a telephony provider is contracted, calls are written on the record and nothing rings.",
    ),
    ("Decision 0052",),
    ("service-intake",),
)

EMAIL = flow(
    "email-thread",
    "Email Thread",
    G,
    "comms.inbox",
    "/team/inbox",
    "The shared mailbox keeps each conversation as a thread: open, waiting or closed, assigned "
    "to one team member and filed on the record it concerns.",
    ("Sender", "Team Member", "Platform"),
    (
        start("s", "Sender", "Email arrives"),
        step("thread", "Platform", "Thread it in the shared mailbox", col=1),
        step(
            "assign",
            "Team Member",
            "Assign it",
            "comms.email:assign",
            "One team member owns the conversation.",
        ),
        step(
            "file",
            "Team Member",
            "File it on the record",
            "comms.email:file_thread",
            "A resident's, vendor's or prospect's record.",
        ),
        step(
            "reply",
            "Team Member",
            "Reply with your signature, or add an internal note",
            "comms.email:send",
            "Replies come back to the shared mailbox.",
        ),
        ask("done", "Team Member", "Anything still owed?"),
        step(
            "wait",
            "Team Member",
            "Set it to Waiting",
            "comms.email:set_status",
            "Waiting on the other side.",
            col=6,
        ),
        end("closed", "Team Member", "Closed", col=7),
    ),
    (
        ("s", "thread"),
        ("thread", "assign"),
        ("assign", "file"),
        ("file", "reply"),
        ("reply", "done"),
        ("done", "wait", "Yes"),
        ("done", "closed", "No"),
        ("wait", "reply", "They answer"),
    ),
    ("A thread can become a service intake from its latest message.",),
    ("Decision 0055",),
    ("service-intake",),
)

DIGEST = flow(
    "daily-digest",
    "Daily Resident Digest",
    G,
    "comms.digest",
    "/team/digest",
    "The team writes the day's Digest in its own words from what the record knows about the "
    "day, and publishes it once to every adult who wants it.",
    ("Platform", "Team Member", "Residents"),
    (
        step(
            "facts",
            "Platform",
            "Gather the day's facts",
            "digest.service:facts",
            "Households appear by salutation only; home site numbers never do.",
        ),
        step("write", "Team Member", "Write the Digest in your own words"),
        step(
            "words",
            "Platform",
            "Fair housing wording check",
            "fairhousing.service:guard",
            "Held words are not sent.",
        ),
        step(
            "send",
            "Team Member",
            "Publish and send",
            "digest.service:publish_and_send",
            "Once only.",
        ),
        end("e", "Residents", "Received by email or text"),
    ),
    (("facts", "write"), ("write", "words"), ("words", "send"), ("send", "e")),
    ("Defaults: every evening, by email, every category. Each person can change theirs.",),
    ("Decision 0047", "D04 §05A"),
    (),
)

REVIEWS = flow(
    "review-response",
    "Review Response",
    G,
    "portfolio.reviews",
    "/team/community/reviews",
    "Reviews from public sites and residents' own reviews sit together. The property's reply "
    "is recorded beside a review, once.",
    ("Reviewer", "Team Member"),
    (
        start("s", "Reviewer", "A review is written"),
        step(
            "add",
            "Team Member",
            "Bring in the online review as it appears",
            "reputation.service:add_online_review",
            "Or the resident leaves it from the portal.",
        ),
        step(
            "reply",
            "Team Member",
            "Reply",
            "reputation.service:reply",
            "A reply needs its words, and is recorded once.",
        ),
        end("e", "Reviewer", "Reply on the record"),
    ),
    (("s", "add"), ("add", "reply"), ("reply", "e")),
    ("The waiting tab lists every review still without a reply.",),
    ("Decision 0036",),
    ("survey",),
)

FLOWS = (SURVEY, POLL, BROADCAST, CALL, EMAIL, DIGEST, REVIEWS)
