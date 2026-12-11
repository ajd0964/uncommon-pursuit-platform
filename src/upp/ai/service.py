"""Drafts, reviews and switches (decision 0054).

`draft` is the only way a feature asks a model for words. In order it: refuses unless the
feature is switched on at the property; drops protected-trait fields from the context;
sends any sensitive moment to a person with no model call; pseudonymizes; calls the engine
with the feature's registered prompt; restores the names; runs the Register check; and
writes the action to the chained ledger. Nothing it returns is sent anywhere: a person
approves, edits or discards it with `review`."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.ai import guard, register_check
from upp.ai.gateway import Engine, engine_from_env
from upp.ai.pseudonym import Pseudonymizer
from upp.ai.register import BY_CODE
from upp.fairhousing import service as fair_housing

BASE_CANON = "D16 §03 Question 1 and Rule 5; D24 §11; D02 §06"
BASE_SYSTEM = (
    "You draft words for a member of a residential community's team, who will read, change "
    "or discard your draft before anything is sent. Write as that person, in plain, warm, "
    "precise sentences: no formula phrases, no pressure, no promotion, no exclamation marks, "
    "never 'tenant'. Use only facts given in the context; where a fact is missing, leave it "
    "out rather than guess. Never decide or promise anything about money, a lease, an "
    "application, a rule or a person's housing. People are shown as tokens such as "
    "[PERSON 1]; keep each token exactly as written. Return only the draft."
)


# Where a draft will be read, as the fair housing wording log names it (decision 0053).
SURFACES = (
    "message",
    "broadcast",
    "digest",
    "survey",
    "poll",
    "amenity",
    "community",
    "criteria",
    "report",  # close commentary read by owners and investors (decision 0060)
    "service",  # service intake proposals (decision 0065)
)


class AIOff(RuntimeError):
    """The feature is not switched on where it was asked for."""


class AIRefused(ValueError):
    """A request the platform does not send to a model, in words a person can act on."""


@dataclass(frozen=True)
class Drafted:
    action_id: uuid.UUID
    status: str  # drafted | escalated | refused (held for fair housing wording)
    text: str | None
    findings: list[str]
    escalation: str | None
    dropped: list[str]


def is_on(session: Session, feature: str, property_id: uuid.UUID) -> bool:
    return bool(
        session.execute(text("SELECT ai.is_on(:f, :p)"), {"f": feature, "p": property_id}).scalar()
    )


def set_switch(
    session: Session, feature: str | None, property_id: uuid.UUID | None, state: str, reason: str
) -> None:
    if feature is not None and feature not in BY_CODE:
        raise AIRefused("That AI feature is not in the register.")
    if feature is not None and state == "on" and BY_CODE[feature].level == "prohibited":
        raise AIRefused("A Prohibited AI feature is never switched on.")
    if not (reason or "").strip():
        raise AIRefused("Say why, so the record shows it.")
    session.execute(
        text(
            "INSERT INTO ai.switch (feature_code, property_id, state, reason) "
            "VALUES (:f, :p, :s, :r)"
        ),
        {"f": feature, "p": property_id, "s": state, "r": reason.strip()},
    )


def prompt_for(session: Session, feature: str, canon_section: str, system_text: str) -> uuid.UUID:
    """The registered prompt for a feature: the latest version if its words are unchanged,
    otherwise a new version. A prompt is never edited in place."""
    row = session.execute(
        text(
            "SELECT id, version, canon_section, system_text FROM ai.prompt "
            "WHERE feature_code = :f ORDER BY version DESC LIMIT 1"
        ),
        {"f": feature},
    ).first()
    if row and row.system_text == system_text and row.canon_section == canon_section:
        return row.id
    return session.execute(
        text(
            "INSERT INTO ai.prompt (feature_code, version, canon_section, system_text) "
            "VALUES (:f, :v, :c, :s) RETURNING id"
        ),
        {"f": feature, "v": (row.version + 1) if row else 1, "c": canon_section, "s": system_text},
    ).scalar_one()


def _record(session: Session, **values) -> uuid.UUID:
    values.setdefault("prompt_id", None)
    values.setdefault("subject_kind", None)
    values.setdefault("subject_id", None)
    values.setdefault("output_text", None)
    values.setdefault("findings", [])
    values.setdefault("escalation", None)
    values.setdefault("tokens_in", 0)
    values.setdefault("tokens_out", 0)
    values.setdefault("cost", 0)
    return session.execute(
        text(
            "INSERT INTO ai.action (feature_code, property_id, prompt_id, subject_kind, "
            "subject_id, engine, model, input_digest, output_text, register_findings, "
            "escalation, status, tokens_in, tokens_out, cost_usd) VALUES (:feature, "
            ":property_id, :prompt_id, :subject_kind, :subject_id, :engine, :model, "
            ":digest, :output_text, :findings, :escalation, :status, :tokens_in, "
            ":tokens_out, :cost) RETURNING id"
        ),
        values,
    ).scalar_one()


# The AI's name (owner 2026-12-09): always disclosed as AI.
STEWARD = "Steward"


def draft(
    session: Session,
    feature: str,
    property_id: uuid.UUID,
    request: str,
    *,
    context: dict | None = None,
    names: list[str] | None = None,
    subject: tuple[str, uuid.UUID] | None = None,
    canon_section: str = BASE_CANON,
    system_text: str = BASE_SYSTEM,
    engine: Engine | None = None,
    surface: str = "message",
) -> Drafted:
    f = BY_CODE.get(feature)
    if f is None:
        raise AIRefused("That AI feature is not in the register.")
    if f.level == "prohibited":
        raise AIRefused(f"{f.name}: the canon gives this to a person; AI is not used.")
    if f.level not in ("L1", "L2"):
        raise AIRefused(f"{f.name} reads and flags; it does not draft.")
    if not (request or "").strip():
        raise AIRefused("Say what the draft is for.")
    if surface not in SURFACES:
        raise AIRefused("Say where the draft will be read.")
    if not is_on(session, feature, property_id):
        raise AIOff(f"{f.name} is switched off here.")

    kept, dropped = guard.clean_context(context or {})
    body = f"Context:\n{json.dumps(kept, default=str, indent=1)}\n\nRequest: {request.strip()}"
    digest = hashlib.sha256(body.encode()).hexdigest()
    engine = engine or engine_from_env()
    common = {
        "feature": feature,
        "property_id": property_id,
        "subject_kind": subject[0] if subject else None,
        "subject_id": subject[1] if subject else None,
        "engine": engine.name,
        "model": engine.model,
        "digest": digest,
    }

    topic = guard.escalation(body)
    if topic:
        aid = _record(session, status="escalated", escalation=topic, **common)
        return Drafted(aid, "escalated", None, [], topic, dropped)

    prompt_id = prompt_for(session, feature, canon_section, system_text)
    masker = Pseudonymizer(names=list(names or []))
    reply = engine.complete(system_text, masker.strip(body))
    words = masker.restore(reply.text).strip()
    found = register_check.findings(words)
    # The fair housing wording guard reads every draft before a person sees it (register
    # A52, decision 0053): held words keep the draft from the queue; flagged words are shown
    # to the reviewer beside the Register findings. The guard logs to fairhousing.wording_check
    # in this transaction, with the ledger row.
    try:
        flagged = fair_housing.guard(session.connection(), property_id, surface, words)
    except fair_housing.WordingHeld as held:
        aid = _record(
            session,
            status="refused",
            prompt_id=prompt_id,
            output_text=words,
            findings=found,
            escalation=str(held)[:2000],
            tokens_in=reply.tokens_in,
            tokens_out=reply.tokens_out,
            cost=reply.cost,
            **{**common, "model": reply.model},
        )
        return Drafted(aid, "refused", None, found, str(held), dropped)
    found += [f"Fair housing: {f.matched}" for f in flagged]
    aid = _record(
        session,
        status="drafted",
        prompt_id=prompt_id,
        output_text=words,
        findings=found,
        tokens_in=reply.tokens_in,
        tokens_out=reply.tokens_out,
        cost=reply.cost,
        **{**common, "model": reply.model},
    )
    from upp.notify import events

    events.steward_drafted(session, property_id, aid, STEWARD, f.name.lower())
    return Drafted(aid, "drafted", words, found, None, dropped)


INSIGHT_SYSTEM = (
    "You help a member of a residential community's team prepare. You are given numbered "
    "facts from the community's own record. Answer only from them. End every line with the "
    "number of each fact it rests on, in square brackets, such as [2] or [1][4]. Never guess "
    "at a person's feelings, health, beliefs, family or finances beyond what a fact states; "
    "never score or label a person. People are shown as tokens such as [PERSON 1]; keep each "
    "token exactly as written. Plain sentences, no headings, no more lines than asked."
)
CITE = re.compile(r"\[(\d{1,3})\]")


@dataclass(frozen=True)
class Answered:
    action_id: uuid.UUID
    lines: list[tuple[str, list[int]]]  # each line with the facts it cites
    facts: list[tuple[str, str | None]]  # (fact, link to the record)
    dropped: int  # lines the model gave that cited no fact, left out


def insight(
    session: Session,
    feature: str,
    property_id: uuid.UUID,
    ask: str,
    facts: list[tuple[str, str | None]],
    *,
    names: list[str] | None = None,
    subject: tuple[str, uuid.UUID] | None = None,
    canon_section: str = BASE_CANON,
    system_text: str = INSIGHT_SYSTEM,
    engine: Engine | None = None,
) -> Answered:
    """An L0 answer from numbered facts of the record. It sends nothing and needs no
    approval. A line that cites no fact it was given is dropped (the grounding check), so
    every line shown can be traced to the record."""
    f = BY_CODE.get(feature)
    if f is None:
        raise AIRefused("That AI feature is not in the register.")
    if f.level != "L0":
        raise AIRefused(f"{f.name} drafts; it does not answer on its own.")
    if not facts:
        raise AIRefused("There is nothing on the record to read yet.")
    if not is_on(session, feature, property_id):
        raise AIOff(f"{f.name} is switched off here.")
    numbered = "\n".join(f"[{i}] {fact}" for i, (fact, _) in enumerate(facts, 1))
    body = f"Ask: {ask.strip()}\n\nFacts:\n{numbered}\n\nAnswer:"
    engine = engine or engine_from_env()
    prompt_id = prompt_for(session, feature, canon_section, system_text)
    masker = Pseudonymizer(names=list(names or []))
    reply = engine.complete(system_text, masker.strip(body))
    words = masker.restore(reply.text).strip()
    kept, dropped = [], 0
    for line in (x.strip(" -•\t") for x in words.splitlines()):
        if not line:
            continue
        cites = sorted({int(n) for n in CITE.findall(line) if 1 <= int(n) <= len(facts)})
        if not cites:
            dropped += 1
            continue
        kept.append((CITE.sub("", line).strip(), cites))
    output = "\n".join(t + " " + "".join(f"[{n}]" for n in c) for t, c in kept) or "(none)"
    aid = _record(
        session,
        feature=feature,
        property_id=property_id,
        subject_kind=subject[0] if subject else None,
        subject_id=subject[1] if subject else None,
        engine=engine.name,
        model=reply.model,
        digest=hashlib.sha256(body.encode()).hexdigest(),
        status="answered",
        prompt_id=prompt_id,
        output_text=output,
        findings=[f"Uncited lines dropped: {dropped}"] if dropped else [],
        tokens_in=reply.tokens_in,
        tokens_out=reply.tokens_out,
        cost=reply.cost,
    )
    return Answered(aid, kept, facts, dropped)


def latest_answer(session: Session, feature: str, subject: tuple[str, uuid.UUID]) -> dict | None:
    row = session.execute(
        text(
            "SELECT id, output_text, created_at, created_by, engine, model FROM ai.action "
            "WHERE feature_code = :f AND subject_kind = :k AND subject_id = :s "
            "AND status = 'answered' ORDER BY seq DESC LIMIT 1"
        ),
        {"f": feature, "k": subject[0], "s": subject[1]},
    ).first()
    if row is None:
        return None
    out = dict(row._mapping)
    out["lines"] = [
        (CITE.sub("", ln).strip(), [int(n) for n in CITE.findall(ln)])
        for ln in (row.output_text or "").splitlines()
        if ln.strip() and ln.strip() != "(none)"
    ]
    return out


def review(
    session: Session,
    action_id: uuid.UUID,
    decision: str,
    final_text: str | None = None,
    note: str | None = None,
) -> None:
    if decision not in ("approved", "edited", "discarded"):
        raise AIRefused("Approve, edit or discard.")
    original = session.execute(
        text("SELECT output_text FROM ai.action WHERE id = :a AND status = 'drafted'"),
        {"a": action_id},
    ).scalar()
    if original is None:
        raise AIRefused("That draft is not here.")
    if decision == "discarded":
        final = None
    elif decision == "approved":
        final = original
    else:
        final = (final_text or "").strip()
        if not final:
            raise AIRefused("An edited draft needs its words.")
        if final == original:
            decision = "approved"
    if final is not None:
        try:
            fair_housing.floor(final)
        except fair_housing.WordingHeld as held:
            raise AIRefused(str(held)) from held
    session.execute(
        text(
            "INSERT INTO ai.review (action_id, decision, final_text, note) VALUES (:a, :d, :t, :n)"
        ),
        {"a": action_id, "d": decision, "t": final, "n": (note or "").strip() or None},
    )


QUEUE_SQL = """
SELECT x.id, x.feature_code, f.name AS feature, f.level, x.property_id, x.subject_kind,
       x.subject_id, x.output_text, x.register_findings, x.engine, x.model, x.created_at,
       x.created_by
  FROM ai.action x JOIN ai.feature f ON f.code = x.feature_code
 WHERE x.property_id = ANY(:p) AND x.status = 'drafted'
   AND coalesce(x.subject_kind, '') <> 'intake'  -- decided on the intake screen
   AND NOT EXISTS (SELECT 1 FROM ai.review r WHERE r.action_id = x.id)
 ORDER BY x.created_at
"""

LEDGER_SQL = """
SELECT x.id, x.seq, x.feature_code, f.name AS feature, x.status, x.escalation, x.engine,
       x.model, x.tokens_in, x.tokens_out, x.cost_usd, x.register_findings, x.created_at,
       x.created_by, r.decision, r.reviewed_by, r.reviewed_at
  FROM ai.action x JOIN ai.feature f ON f.code = x.feature_code
  LEFT JOIN ai.review r ON r.action_id = x.id
 WHERE x.property_id = ANY(:p)
 ORDER BY x.seq DESC
 LIMIT :n
"""


def queue(session: Session, props: list[uuid.UUID]) -> list[dict]:
    return [dict(r._mapping) for r in session.execute(text(QUEUE_SQL), {"p": props})]


def ledger(session: Session, props: list[uuid.UUID], limit: int = 50) -> list[dict]:
    return [dict(r._mapping) for r in session.execute(text(LEDGER_SQL), {"p": props, "n": limit})]


def figures(session: Session, props: list[uuid.UUID]) -> dict:
    row = session.execute(
        text(
            "SELECT count(*) FILTER (WHERE x.status = 'drafted' AND r.id IS NULL "
            "AND coalesce(x.subject_kind, '') <> 'intake') AS waiting, "
            "count(*) FILTER (WHERE x.status = 'escalated') AS escalated, "
            "count(*) FILTER (WHERE x.status = 'refused') AS held, "
            "count(r.id) FILTER (WHERE r.decision = 'approved') AS approved, "
            "count(r.id) FILTER (WHERE r.decision = 'edited') AS edited, "
            "count(r.id) FILTER (WHERE r.decision = 'discarded') AS discarded, "
            "coalesce(sum(x.cost_usd), 0) AS cost "
            "FROM ai.action x LEFT JOIN ai.review r ON r.action_id = x.id "
            "WHERE x.property_id = ANY(:p) AND x.created_at > now() - interval '30 days'"
        ),
        {"p": props},
    ).first()
    return dict(row._mapping)


def broken_link(session: Session) -> int | None:
    """The first ledger row whose digest does not follow, or None if the chain holds."""
    return session.execute(text("SELECT ai.verify_chain()")).scalar()


def switches(session: Session, property_id: uuid.UUID | None) -> dict:
    """For the controls screen: each feature's state here, and whether all AI is stopped."""
    rows = session.execute(
        text(
            "SELECT feature_code, property_id, state, reason, set_at, set_by "
            "FROM ai.switch_now WHERE property_id IS NULL OR property_id = :p"
        ),
        {"p": property_id},
    ).all()
    out: dict = {"stopped": None, "features": {}}
    for r in rows:
        m = dict(r._mapping)
        if r.feature_code is None:
            if r.state == "off":
                out["stopped"] = m
            continue
        slot = out["features"].setdefault(r.feature_code, {})
        slot["here" if r.property_id else "everywhere"] = m
    return out
