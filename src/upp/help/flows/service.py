"""Service and maintenance (decisions 0008, 0021 to 0024, 0043, 0046, 0065)."""

from upp.help.model import ask, end, flow, start, step

G = "Service And Maintenance"

INTAKE = flow(
    "service-intake",
    "Service Intake",
    G,
    "service.intake",
    "/team/intake",
    "Everything a resident asks for by call, text, email or voicemail lands in one queue, "
    "oldest first, in their own words. A team member decides whether each becomes a service "
    "request. Its clock runs from the moment it arrived.",
    ("Resident Or Caller", "Team Member", "Platform"),
    (
        start("s", "Resident Or Caller", "Call, text, email or voicemail"),
        step(
            "record",
            "Team Member",
            "Record the intake in their words",
            "service.intake:record",
        ),
        step(
            "queue",
            "Platform",
            "Wait in the queue, oldest first",
            "service.intake:waiting",
        ),
        ask("becomes", "Team Member", "Becomes a request?"),
        step(
            "file",
            "Team Member",
            "File it as a service request",
            "service.intake:file_request",
            col=4,
        ),
        step(
            "close",
            "Platform",
            "Close it with the reason",
            "service.intake:close",
            col=4,
        ),
        end("e", "Team Member", "Service Request begins", col=5),
        end("x", "Platform", "Closed, reason kept", col=5),
    ),
    (
        ("s", "record"),
        ("record", "queue"),
        ("queue", "becomes"),
        ("becomes", "file", "Yes"),
        ("becomes", "close", "No"),
        ("file", "e"),
        ("close", "x"),
    ),
    ("An intake is decided once. Anything new is a new intake.",),
    ("Decision 0065", "D02 §06"),
    ("service-request",),
)

REQUEST = flow(
    "service-request",
    "Service Request",
    G,
    "service.requests",
    "/team/requests",
    "A service request runs on two clocks set by the standard in force: the response clock and "
    "the resolution clock. The platform records whether each was met.",
    ("Resident", "Team Member", "Technician Or Vendor", "Platform"),
    (
        start("s", "Resident", "Resident reports a need"),
        step(
            "report",
            "Team Member",
            "Record the request",
            "service.service:report_issue",
        ),
        step("clocks", "Platform", "Start the response and resolution clocks", col=2),
        step(
            "respond",
            "Team Member",
            "First response",
            "service.service:respond",
            col=3,
        ),
        step(
            "assign",
            "Team Member",
            "Assign a technician or vendor",
            "service.service:assign",
        ),
        step(
            "schedule",
            "Team Member",
            "Schedule the work order",
            "service.service:schedule_work_order",
        ),
        step(
            "work",
            "Technician Or Vendor",
            "Do the work and complete the work order",
            "service.service:complete_work_order",
        ),
        step(
            "resolve",
            "Technician Or Vendor",
            "Resolve the request",
            "service.actions:resolve_request",
        ),
        ask("right", "Resident", "Right the first time?"),
        end("done", "Resident", "Request resolved", col=9),
        end("rec", "Team Member", "Service Recovery begins", col=9),
    ),
    (
        ("s", "report"),
        ("report", "clocks"),
        ("clocks", "respond"),
        ("respond", "assign"),
        ("assign", "schedule"),
        ("schedule", "work"),
        ("work", "resolve"),
        ("resolve", "right"),
        ("right", "done", "Yes"),
        ("right", "rec", "No"),
    ),
    (
        "In Field Mode, arriving at the home records the first response when none is recorded yet.",
        "Preventive work carries no resolution clock of its own, and it cannot resolve while a checklist step is unmarked.",
        "Parts issued to a request are costed to it, and to its equipment when it names one.",
    ),
    ("Decision 0008", "Decision 0019", "D02 §06", "D24 §09"),
    ("service-intake", "service-recovery", "field-visit"),
)

RECOVERY = flow(
    "service-recovery",
    "Service Recovery",
    G,
    "service.recovery",
    "/team/requests",
    "When something goes wrong for a resident, the Recovery Sequence runs in its fixed order. "
    "It is complete only when the person confirms, in their own words, and it is reviewed at "
    "the next Lineup.",
    ("Team Member", "Resident", "Daily Lineup"),
    (
        start("open", "Team Member", "Something went wrong"),
        step(
            "ack",
            "Team Member",
            "Acknowledge, without defense",
            "service.service:acknowledge",
        ),
        step(
            "sorry",
            "Team Member",
            "Apologize, naming what went wrong",
            "service.service:apologize",
        ),
        step(
            "act",
            "Team Member",
            "Act now: who owns it, and when",
            "service.service:act",
        ),
        step(
            "gesture",
            "Team Member",
            "Leave something behind",
            "service.service:leave_something_behind",
        ),
        ask("confirms", "Resident", "Confirms, in their own words?"),
        step(
            "confirm",
            "Team Member",
            "Record their confirmation",
            "service.service:confirm_satisfaction",
            col=6,
        ),
        step(
            "review",
            "Daily Lineup",
            "Review at the Lineup",
            "service.service:mark_recoveries_reviewed",
        ),
        end("e", "Daily Lineup", "Recovery complete"),
    ),
    (
        ("open", "ack"),
        ("ack", "sorry"),
        ("sorry", "act"),
        ("act", "gesture"),
        ("gesture", "confirms"),
        ("confirms", "act", "No"),
        ("confirms", "confirm", "Yes"),
        ("confirm", "review"),
        ("review", "e"),
    ),
    (
        "Open the recovery on the request first. Its five steps are 1 to 5 above.",
        "The database refuses the steps out of order.",
        "A gesture is never refused for its size.",
    ),
    ("Decision 0008", "D02 §06"),
    ("service-request", "daily-lineup"),
)

FIELD_VISIT = flow(
    "field-visit",
    "Field Visit",
    G,
    "service.field",
    "/field",
    "Field Mode is the phone in a technician's hand at the home. It works without signal and "
    "sends what was done once the phone is back online.",
    ("Technician", "Platform"),
    (
        step(
            "open",
            "Technician",
            "Open the request in Field Mode",
            "service.field:visit",
        ),
        step(
            "arrive",
            "Technician",
            "Arrive",
            "service.field:arrive",
        ),
        step(
            "note",
            "Technician",
            "Notes and photos",
            "service.field:add_photo",
        ),
        ask(
            "steps",
            "Platform",
            "Every field step done?",
            "service.field:resolve_on_site",
        ),
        step(
            "resolve",
            "Technician",
            "Resolve on site",
            "service.field:resolve_on_site",
            col=4,
        ),
        end("e", "Technician", "Resolved, clock recorded"),
    ),
    (
        ("open", "arrive"),
        ("arrive", "note"),
        ("note", "steps"),
        ("steps", "note", "No"),
        ("steps", "resolve", "Yes"),
        ("resolve", "e"),
    ),
    (
        "Without signal, each action waits on the phone and is sent, in the order made, when signal returns.",
    ),
    ("Decision 0021", "Decision 0022"),
    ("service-request", "home-site-walk"),
)

WALK = flow(
    "home-site-walk",
    "Home Site Walk",
    G,
    "service.inspections",
    "/team/walks",
    "A team member walks a route of home sites with the community's checklist. Each site is "
    "marked OK or noted with a photo. A note can open a maintenance request on the spot.",
    ("Team Member", "Platform"),
    (
        step(
            "start",
            "Team Member",
            "Start the walk of a route",
            "service.walk:start",
        ),
        ask("ok", "Team Member", "All checks OK at this site?"),
        step(
            "mark_ok",
            "Team Member",
            "Mark the site OK",
            "service.walk:mark_ok",
            col=2,
        ),
        step(
            "mark_note",
            "Platform",
            "Record the note with its photo",
            "service.walk:mark_note",
            col=2,
        ),
        ask("more", "Team Member", "More sites on the route?", col=3),
        end("e", "Team Member", "Walk complete", col=4),
    ),
    (
        ("start", "ok"),
        ("ok", "mark_ok", "Yes"),
        ("ok", "mark_note", "No"),
        ("mark_ok", "more"),
        ("mark_note", "more"),
        ("more", "ok", "Yes"),
        ("more", "e", "No"),
    ),
    ("The checks in force when the walk began stay its checks to the end.",),
    ("Decision 0023",),
    ("field-visit",),
)

PREVENTIVE = flow(
    "preventive-maintenance",
    "Preventive Maintenance",
    G,
    "service.preventive",
    "/team/maintenance",
    "Equipment is put on plans built from templates. When a piece comes due, the platform "
    "opens the request and work order. The technician works the checklist, and a failed step "
    "opens a corrective request on the same piece.",
    ("Maintenance Supervisor", "Platform", "Technician"),
    (
        step(
            "template",
            "Maintenance Supervisor",
            "Build the template",
            "service.pm:create_template",
        ),
        step(
            "plan",
            "Maintenance Supervisor",
            "Put equipment on a plan",
            "service.pm:add_plan",
        ),
        step(
            "generate",
            "Platform",
            "Open the work as each piece comes due",
            "service.pm:generate",
        ),
        ask("service", "Technician", "Piece in service?"),
        step(
            "skip",
            "Technician",
            "Skip, with the reason",
            "service.pm:skip",
            col=4,
        ),
        step(
            "mark",
            "Technician",
            "Mark each step",
            "service.pm:mark",
            col=5,
        ),
        step(
            "complete",
            "Technician",
            "Complete the work",
            "service.pm:complete",
        ),
        ask("failed", "Platform", "Any step failed?"),
        end("corr", "Platform", "Corrective request opened", col=8),
        end("done", "Technician", "Done, counted in compliance", col=8),
        end("skipped", "Platform", "Skipped, counted in compliance", col=5),
    ),
    (
        ("template", "plan"),
        ("plan", "generate"),
        ("generate", "service"),
        ("service", "skip", "No"),
        ("service", "mark", "Yes"),
        ("skip", "skipped"),
        ("mark", "complete"),
        ("complete", "failed"),
        ("failed", "corr", "Yes"),
        ("failed", "done", "No"),
    ),
    (
        "Generating again is safe: a piece with open work is skipped.",
        "Compliance counts work done by its date, done late, open past its date, and skipped.",
    ),
    ("Decision 0043",),
    ("parts-inventory", "service-request"),
)

PARTS = flow(
    "parts-inventory",
    "Parts Inventory",
    G,
    "service.parts",
    "/team/maintenance/parts",
    "Parts are kept by stockroom and bin at their average cost. They go out to service "
    "requests, come back when unused, and are counted. The reorder point suggests the next "
    "purchase order.",
    ("Maintenance Team", "Platform"),
    (
        start("s", "Maintenance Team", "Parts arrive on a purchase order"),
        step(
            "receipt",
            "Platform",
            "Stock enters its bin at the order's cost",
            "supply.orders:receive",
        ),
        step(
            "issue",
            "Maintenance Team",
            "Issue parts to a service request",
            "supply.stock:issue",
        ),
        step(
            "return",
            "Maintenance Team",
            "Return what was not used",
            "supply.stock:return_unused",
        ),
        step(
            "count",
            "Maintenance Team",
            "Count and adjust",
            "supply.stock:adjust",
        ),
        ask(
            "low",
            "Platform",
            "At or below the reorder point?",
            "supply.stock:state",
        ),
        step(
            "suggest",
            "Platform",
            "Suggest the order back to the maximum",
            "supply.stock:suggest",
            col=6,
        ),
        end("po", "Maintenance Team", "Purchase Order", col=7),
        end("ok", "Platform", "Stock stands", col=7),
    ),
    (
        ("s", "receipt"),
        ("receipt", "issue"),
        ("issue", "return"),
        ("return", "count"),
        ("count", "low"),
        ("low", "suggest", "Yes"),
        ("low", "ok", "No"),
        ("suggest", "po"),
    ),
    (
        "A transfer between two stockrooms of one property moves the parts at average cost and posts nothing.",
    ),
    ("Decision 0046",),
    ("purchase-order", "preventive-maintenance"),
)

LINEUP = flow(
    "daily-lineup",
    "Daily Lineup",
    G,
    "service.lineup",
    "/team/dashboard",
    "Each shift opens with the Lineup's five elements. The Standard of the Day rotates S1 to S7.",
    ("Platform", "Lineup Leader"),
    (
        step(
            "standard",
            "Platform",
            "Set the Standard of the Day",
            "service.service:next_standard_of_the_day",
        ),
        step(
            "hold",
            "Lineup Leader",
            "Hold the Lineup's five elements",
            "service.service:hold_lineup",
        ),
        ask("senior", "Lineup Leader", "Senior designee named?"),
        step("log", "Platform", "Write the designee to the daily log", col=3),
        step(
            "recoveries",
            "Lineup Leader",
            "Review confirmed recoveries",
            "service.service:mark_recoveries_reviewed",
            col=4,
        ),
        end("e", "Lineup Leader", "Shift begins"),
    ),
    (
        ("standard", "hold"),
        ("hold", "senior"),
        ("senior", "log", "Yes"),
        ("senior", "recoveries", "No"),
        ("log", "recoveries"),
        ("recoveries", "e"),
    ),
    (),
    ("D02 §02", "Decision 0008"),
    ("service-recovery",),
)

INCIDENT = flow(
    "incident-report",
    "Incident Report",
    G,
    "service.incidents",
    "/team/requests",
    "An incident is recorded the moment it is found. Its report clock runs from discovery, "
    "set by the standard for its kind.",
    ("Team Member", "Platform"),
    (
        start("s", "Team Member", "Incident discovered"),
        step(
            "report",
            "Team Member",
            "Report the incident",
            "service.service:report_incident",
        ),
        step("clock", "Platform", "Set the standard and the report due time", col=2),
        end("e", "Team Member", "Report due by its clock", col=3),
    ),
    (("s", "report"), ("report", "clock"), ("clock", "e")),
    ("An incident can be linked to the service request it came from.",),
    ("D02 §18, §22", "D24 §08"),
    ("service-request",),
)

FLOWS = (INTAKE, REQUEST, RECOVERY, FIELD_VISIT, WALK, PREVENTIVE, PARTS, LINEUP, INCIDENT)
