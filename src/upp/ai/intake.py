"""Service intake proposals (register A28, decision 0065, AI Strategy PR AI-3).

For a need waiting in intake, AI proposes how to file it: the category, a one-line
summary and the one question the team should ask before acting. The proposal is an
ordinary draft in the AI ledger (subject 'intake'), so every guard in `service.draft` holds:
the feature must be on at the property; names, phone numbers and account numbers never
leave; words about safety, health, an accommodation, discrimination, the law or someone's
welfare send the intake to a person with no model call at all; the fair housing wording
guard reads what comes back. The team member filing the request decides; their decision is
the draft's review (approved when filed as proposed, edited when changed, discarded when
closed).

Only the words go to the model. Photos stay on the platform: a photo can show a person, and
photos of people are a protected-trait proxy (FairHousingAuditMemo 2026-12-08)."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.ai import service as ai
from upp.ai.gateway import DemonstrationEngine, Engine, Reply, engine_from_env
from upp.service.intake import FILE_AS

FEATURE = "A28"
CANON = "D16 §03 Rule 2 Accept Every Channel; D02 §06 Service Standards; D24 §11"
ASK = "Propose how to file these words as a service request."
SYSTEM = (
    "You help a residential community's team file a need that reached them in a resident's "
    "own words, by text, email, phone, letter or in person. A team member reads your "
    "proposal and decides; you file nothing. Reply in exactly three lines and nothing else:\n"
    "Category: <one code from the list below>\n"
    "Summary: <one plain sentence of at most 80 characters naming what needs attention and "
    "where, as the resident described it>\n"
    "Ask: <the one question the team should ask before acting, or none>\n"
    "Codes: "
    + "; ".join(f"{code} ({words.lower()})" for code, words in FILE_AS)
    + ". Use only what the words say; where something is missing, ask rather than guess. "
    "Never decide or promise anything about money, a lease, a rule or a person's housing. "
    "People are shown as tokens such as [PERSON 1]; keep each token exactly as written."
)
LINE = re.compile(r"^\s*(category|summary|ask)\s*:\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class Proposal:
    action_id: uuid.UUID
    status: str  # drafted | escalated | refused
    category: str | None = None
    summary: str | None = None
    ask: str | None = None
    findings: list[str] = field(default_factory=list)
    escalation: str | None = None
    decided: str | None = None  # the review decision, once the intake is decided


def parse(words: str | None) -> tuple[str | None, str | None, str | None, list[str]]:
    """Category, summary and question from a proposal, with what did not read."""
    got = {k.casefold(): v for k, v in LINE.findall(words or "")}
    problems = []
    category = got.get("category", "").strip().strip("`'\"").casefold() or None
    if category not in dict(FILE_AS):
        problems.append("The proposal named no category the platform files under.")
        category = None
    summary = " ".join(got.get("summary", "").split())[:200] or None
    if summary is None:
        problems.append("The proposal gave no summary.")
    ask = " ".join(got.get("ask", "").split()) or None
    if ask and ask.casefold().rstrip(".") in ("none", "no", "n/a"):
        ask = None
    return category, summary, ask, problems


def compose(category: str, summary: str, ask: str | None = None) -> str:
    """A filing written the way a proposal is, so a review compares like with like."""
    return f"Category: {category}\nSummary: {summary}\nAsk: {ask or 'none'}"


class DemonstrationIntake(DemonstrationEngine):
    """No outside call: a plain keyword reading of the words, so intake works end to end in
    development and the demonstration. Marked as the demonstration engine in the ledger."""

    RULES = (
        ("package", ("package", "parcel", "delivery", "delivered", "ups", "fedex", "amazon")),
        ("noise_neighbor", ("noise", "loud", "neighbor", "neighbour", "barking", "party")),
        (
            "routine_maintenance",
            (
                "leak",
                "leaking",
                "drip",
                "broken",
                "not working",
                "won't",
                "clog",
                "clogged",
                "repair",
                "fix",
                "furnace",
                "heat",
                "heater",
                "light",
                "door",
                "window",
                "toilet",
                "sink",
                "faucet",
                "water heater",
                "pothole",
                "tree",
                "sewer",
            ),
        ),
        ("resident_inquiry", ("question", "when", "how do", "office", "bill", "statement")),
    )

    def complete(self, system: str, prompt: str) -> Reply:
        words = ""
        if prompt.startswith("Context:\n") and "\n\nRequest:" in prompt:
            try:
                words = json.loads(prompt[9:].split("\n\nRequest:", 1)[0]).get("their_words", "")
            except ValueError:
                words = ""
        low = words.casefold()
        category = next(
            (
                c
                for c, keys in self.RULES
                if any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low) for k in keys)
            ),
            "other",
        )
        first = re.split(r"(?<=[.!?])\s|\n", words.strip(), maxsplit=1)[0].strip() or "A need"
        summary = first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "..."
        return Reply(compose(category, summary[:1].upper() + summary[1:]), self.model)


def _engine(engine: Engine | None) -> Engine:
    engine = engine or engine_from_env()
    return DemonstrationIntake() if engine.name == "demonstration" else engine


def propose(
    session: Session,
    intake: dict,
    *,
    names: list[str] | None = None,
    engine: Engine | None = None,
) -> Proposal | None:
    """Ask for a proposal on an intake. None where A28 is off at the property: intake goes
    on without it."""
    if not ai.is_on(session, FEATURE, intake["property_id"]):
        return None
    drafted = ai.draft(
        session,
        FEATURE,
        intake["property_id"],
        ASK,
        context={"channel": intake["channel"], "their_words": intake["their_words"]},
        names=names,
        subject=("intake", intake["id"]),
        canon_section=CANON,
        system_text=SYSTEM,
        engine=_engine(engine),
        surface="service",
    )
    category, summary, ask, problems = parse(drafted.text)
    return Proposal(
        drafted.action_id,
        drafted.status,
        category,
        summary,
        ask,
        list(drafted.findings) + (problems if drafted.status == "drafted" else []),
        drafted.escalation,
    )


def proposal_for(session: Session, intake_id: uuid.UUID) -> Proposal | None:
    """The latest proposal on an intake, with its review once decided."""
    row = session.execute(
        text(
            "SELECT x.id, x.status, x.output_text, x.register_findings, x.escalation, "
            "r.decision FROM ai.action x LEFT JOIN ai.review r ON r.action_id = x.id "
            "WHERE x.feature_code = :f AND x.subject_kind = 'intake' AND x.subject_id = :i "
            "ORDER BY x.seq DESC LIMIT 1"
        ),
        {"f": FEATURE, "i": intake_id},
    ).first()
    if row is None:
        return None
    if row.status != "drafted":
        return Proposal(row.id, row.status, escalation=row.escalation)
    category, summary, ask, problems = parse(row.output_text)
    return Proposal(
        row.id,
        row.status,
        category,
        summary,
        ask,
        list(row.register_findings or []) + problems,
        None,
        row.decision,
    )


def settle(
    session: Session,
    intake_id: uuid.UUID,
    *,
    category: str | None = None,
    summary: str | None = None,
    note: str | None = None,
) -> None:
    """Record the person's decision as the proposal's review: filed as proposed (approved),
    filed changed (edited) or closed (discarded, when no category is given)."""
    p = proposal_for(session, intake_id)
    if p is None or p.status != "drafted" or p.decided:
        return
    if category is None:
        ai.review(session, p.action_id, "discarded", note=note)
        return
    same = category == p.category and " ".join((summary or "").split()) == p.summary
    if same:
        ai.review(session, p.action_id, "approved", note=note)
    else:
        ai.review(session, p.action_id, "edited", compose(category, summary or "", p.ask), note)
