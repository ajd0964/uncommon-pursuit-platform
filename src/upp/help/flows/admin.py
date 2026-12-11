"""Administration, security and data (decisions 0010, 0040, 0054, 0063, 0064, 0068, 0069, 0071)."""

from upp.help.model import ask, end, flow, step

G = "Administration, Security And Data"

ENTITY = flow(
    "entity-shortcode",
    "Entity And Shortcode",
    G,
    "admin.entities",
    "/team/entities",
    "Every entity carries a shortcode of up to four characters that its documents and reports "
    "are filed under. A retired code is kept and never given to anyone again.",
    ("Administrator", "Platform"),
    (
        step(
            "add",
            "Administrator",
            "Add the entity and its shortcode",
            "entity.service:create_entity",
            "Kind, legal name and a code of up to four characters.",
        ),
        step(
            "check",
            "Platform",
            "Check the code's form and that it was never used",
            "entity.service:normalise_shortcode",
            "Upper-cased and trimmed.",
        ),
        step(
            "own",
            "Administrator",
            "Record who owns it, and how much",
            "entity.service:record_ownership",
            "Totals and cycles are checked when it saves.",
        ),
        ask("change", "Administrator", "Code needs to change?"),
        step(
            "new_code",
            "Administrator",
            "Change the code",
            "entity.service:change_shortcode",
            "The old code is retired, kept and never reassigned.",
            col=4,
        ),
        end("e", "Platform", "Files carry the code in force when filed", col=5),
    ),
    (
        ("add", "check"),
        ("check", "own"),
        ("own", "change"),
        ("change", "new_code", "Yes"),
        ("change", "e", "No"),
        ("new_code", "e"),
    ),
    (),
    ("Decision 0001",),
    (),
)

SIGN_IN = flow(
    "sign-in",
    "Sign-In And Two-Step",
    G,
    "admin.people",
    "/security",
    "Signing in takes a password and a second step: an authenticator code or a passkey. Every "
    "failure looks the same, so a response never reveals which check failed or that an account "
    "is locked.",
    ("Person", "Platform", "Team Member"),
    (
        step(
            "password",
            "Person",
            "Enter email and password",
            "identity.service:sign_in",
            "Password, then the person's roles, then the second factor.",
        ),
        ask("enrolled", "Platform", "Second step set up?"),
        step(
            "enrol",
            "Person",
            "Set up an authenticator or passkey",
            "identity.service:finish_enrolment",
            "Confirm with a code from the app; recovery codes are issued once.",
            col=2,
        ),
        step(
            "code",
            "Person",
            "Give the code or use the passkey",
            "identity.passkeys:passkey_sign_in",
            "Or a one-time recovery code.",
            col=3,
        ),
        ask("ok", "Platform", "Every check passed?"),
        end("in", "Person", "Signed in", col=5),
        ask("locked", "Platform", "Locked after repeated failures?", col=5),
        step(
            "release",
            "Team Member",
            "Release the lock, or reset a lost second step",
            "identity.service:release_lockout",
            "Within the team member's own scope.",
            col=6,
        ),
    ),
    (
        ("password", "enrolled"),
        ("enrolled", "enrol", "No"),
        ("enrolled", "code", "Yes"),
        ("enrol", "code"),
        ("code", "ok"),
        ("ok", "in", "Yes"),
        ("ok", "locked", "No"),
        ("locked", "release", "Yes"),
        ("locked", "password", "No"),
        ("release", "password", "Try again"),
    ),
    (
        "A sensitive change asks for a fresh code first.",
        "Authenticator secrets are stored only sealed.",
    ),
    ("Decision 0063", "Decision 0064"),
    ("roles-permissions",),
)

ROLES = flow(
    "roles-permissions",
    "Roles And Permissions",
    G,
    "admin.roles",
    "/team/admin/roles",
    "A role grants five rights on each feature: Enable, View, Add, Edit and Delete. The rail, "
    "the dashboard and every screen and action follow the rights a person's roles hold.",
    ("Administrator", "Platform", "Team Member"),
    (
        step(
            "define",
            "Administrator",
            "Create or open a role",
            "web.team_access:role_create",
            "Name, scope (portfolio, district, property or own) and focus.",
        ),
        step(
            "rights",
            "Administrator",
            "Set Enable, View, Add, Edit, Delete per feature",
            "web.team_access:role_save",
            "Enable off hides the feature and keeps its other rights.",
        ),
        step(
            "assign",
            "Platform",
            "People hold the role at an entity",
            "access.store:assign_role",
            "From a start date.",
        ),
        step(
            "follow",
            "Platform",
            "Rail, dashboard, screens and actions follow the rights",
            "access.store:rights_of",
            "A screen needs View; a destructive action needs Delete; others need Add or Edit.",
        ),
        ask("tries", "Team Member", "Holds the right?"),
        end("ok", "Team Member", "Action done", col=5),
        end("no", "Platform", "Refused: not shown, or 403", col=5),
    ),
    (
        ("define", "rights"),
        ("rights", "assign"),
        ("assign", "follow"),
        ("follow", "tries"),
        ("tries", "ok", "Yes"),
        ("tries", "no", "No"),
    ),
    (
        "Delete governs every destructive action: retire, remove, withdraw, revoke, void, cancel, end, discard, reopen and reverse.",
        "A role is retired, never deleted.",
        "Assigning people to roles from a screen is not built yet. Setup assigns them.",
    ),
    ("Decision 0040", "Decision 0074"),
    ("sign-in",),
)

STEWARD = flow(
    "steward-action",
    "Steward AI Draft",
    G,
    "ai.review",
    "/team/ai",
    "The Steward drafts; a named person decides. Every call is on the AI action ledger, every "
    "draft waits for a person to approve, edit or discard it, and nothing runs unless it is "
    "switched on for the property.",
    ("Team Member", "Steward (AI)", "Reviewer"),
    (
        step(
            "ask",
            "Team Member",
            "Ask for a draft",
            "ai.service:draft",
            "Say what the draft is for and where it will be read.",
        ),
        ask("on", "Steward (AI)", "Switched on and allowed to draft?"),
        end("refused", "Steward (AI)", "Refused, with the reason", col=2),
        ask("sensitive", "Steward (AI)", "Sensitive topic?", col=3),
        end("escalated", "Reviewer", "Escalated to a person", col=4),
        step(
            "draft",
            "Steward (AI)",
            "Draft from the record, on the ledger",
            "ai.service:prompt_for",
            "The prompt names the canon section it applies.",
            col=4,
        ),
        ask(
            "review",
            "Reviewer",
            "Approve, edit or discard?",
            "web.team_ai:review",
            "One decision per draft, by a named team member.",
            col=5,
        ),
        end("used", "Team Member", "Used as approved or edited", col=6),
        end("gone", "Reviewer", "Discarded", col=7),
    ),
    (
        ("ask", "on"),
        ("on", "refused", "No"),
        ("on", "sensitive", "Yes"),
        ("sensitive", "escalated", "Yes"),
        ("sensitive", "draft", "No"),
        ("draft", "review"),
        ("review", "used", "Approve or edit"),
        ("review", "gone", "Discard"),
    ),
    (
        "A moment the canon gives to a person is never given to AI.",
        "The kill switch stops one feature, every feature at one property, or all AI at once.",
        "Protected-trait fields are removed from what the Steward is given.",
    ),
    ("Decision 0054", "D16 §03", "D24 §11"),
    ("close-proposals",),
)

API = flow(
    "api-access",
    "API Access",
    G,
    "admin.api",
    "/team/admin/api",
    "A personal API token carries its holder's own rights, narrowed by the scopes chosen, and "
    "expires on a set day. It can be revoked at once.",
    ("Team Member", "Platform"),
    (
        step(
            "issue",
            "Team Member",
            "Issue a token: scopes and days to expiry",
            "web.team_api:issue",
            "Read only, full, or chosen features.",
        ),
        step("show", "Platform", "Show the token once", col=1),
        step(
            "use",
            "Team Member",
            "Call the API with it",
            "api.app:create_api",
            "Every call is on the record.",
        ),
        ask("needed", "Team Member", "Still needed?"),
        step(
            "revoke",
            "Team Member",
            "Revoke the token",
            "web.team_api:revoke",
            "Revoked at once; its calls stay on the record.",
            col=4,
        ),
        end("e", "Platform", "Expires on its day", col=4),
        end("gone", "Team Member", "Stops working at once", col=5),
    ),
    (
        ("issue", "show"),
        ("show", "use"),
        ("use", "needed"),
        ("needed", "revoke", "No"),
        ("needed", "e", "Yes"),
        ("revoke", "gone"),
    ),
    ("A holder can always revoke their own token. Revoking anyone's needs the Delete right.",),
    ("Decision 0069",),
    ("roles-permissions",),
)

CONVERSION = flow(
    "rent-manager-conversion",
    "Rent Manager Conversion And Tie-Out",
    G,
    "admin.entities",
    "/team/entities",
    "A property comes over from Rent Manager from a saved pull, with opening balances as of a "
    "month end. Each month end is then tied out figure by figure; cutover is ready only when "
    "two consecutive month ends both tie.",
    ("Administrator", "Platform"),
    (
        step(
            "pull",
            "Administrator",
            "Save the Rent Manager pull",
            "conversion.rentmanager:load_pull",
            "Names and contact details in the source files are never read.",
        ),
        step(
            "convert",
            "Platform",
            "Stand up the property; post opening balances",
            "conversion.rentmanager:convert",
            "As of the pull's month end.",
        ),
        step(
            "file",
            "Administrator",
            "File the month-end export",
            "parallel.tieout:file_run",
            "Rent Manager's figures for one date.",
        ),
        step(
            "compare",
            "Platform",
            "Compare every figure",
            "parallel.tieout:compare",
            "Unmapped figures and balances Rent Manager does not show are exceptions.",
        ),
        ask(
            "ready",
            "Platform",
            "Two straight month ends tied?",
            "parallel.tieout:cutover_ready",
            "True only when both tie.",
        ),
        end("yes", "Administrator", "Cutover ready", col=5),
    ),
    (
        ("pull", "convert"),
        ("convert", "file"),
        ("file", "compare"),
        ("compare", "ready"),
        ("ready", "file", "No"),
        ("ready", "yes", "Yes"),
    ),
    ("Kingsbrook is a pilot, not a live cutover.",),
    ("Decision 0009", "Decision 0010"),
    (),
)

TRANSLATION = flow(
    "translation-approval",
    "Translation Approval",
    G,
    "comms.translations",
    "/team/translations",
    "Every translated string is a draft until a second person approves it. Approving retires "
    "the earlier approved translation of the same words.",
    ("Translator", "Approver", "Platform"),
    (
        step(
            "draft",
            "Translator",
            "Draft or import the translation",
            "locale.catalog:add_draft",
            "The same words are recorded once.",
        ),
        ask(
            "ok",
            "Approver",
            "Approve? (not its drafter)",
            "locale.catalog:approve",
            "The database refuses an approval by the drafter or one using a prohibited glossary word.",
        ),
        step("live", "Platform", "Approved; the earlier one retires", col=2),
        step(
            "retire",
            "Approver",
            "Retire the draft",
            "locale.catalog:retire",
            "Retiring needs the Delete right.",
            col=2,
        ),
        end("e", "Platform", "Shown in that language", col=3),
        end("r", "Approver", "Retired", col=3),
    ),
    (
        ("draft", "ok"),
        ("ok", "live", "Yes"),
        ("ok", "retire", "No"),
        ("live", "e"),
        ("retire", "r"),
    ),
    (),
    ("Decision 0068",),
    (),
)

CANON = flow(
    "canon-load",
    "Canon Library Load",
    G,
    "admin.canon",
    "/team/experience/canon",
    "The Principal loads the canon's governing documents once per environment. The platform "
    "shows the canon's own words from them and never a paraphrase.",
    ("Principal", "Platform"),
    (
        step(
            "choose",
            "Principal",
            "Choose the canon files (.docx)",
            "web.team_experience:load",
            "From the Artifacts root.",
        ),
        ask(
            "ok",
            "Platform",
            "A current version?",
            "canon.store:load",
            "A draft, an archived copy, an older version, or a changed file under a loaded version number is refused.",
        ),
        end("no", "Principal", "Refused; nothing written", col=2),
        step("load", "Platform", "Load the passages, read-only", col=3),
        end("e", "Platform", "Shown on Experience Delivery", col=4),
    ),
    (
        ("choose", "ok"),
        ("ok", "no", "No"),
        ("ok", "load", "Yes"),
        ("load", "e"),
    ),
    ("A passage the loaded version does not carry is shown as not found, never re-worded.",),
    ("Decision 0071",),
    (),
)

FLOWS = (ENTITY, SIGN_IN, ROLES, STEWARD, API, CONVERSION, TRANSLATION, CANON)
