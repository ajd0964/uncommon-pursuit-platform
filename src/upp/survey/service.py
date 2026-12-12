"""Surveys: building them, sending them when they are owed, recording the answers, and the
follow-ups the answers call for (decision 0039).

A survey is sent to one person at a time, by email where they have an address and have not
opted out of surveys by email, else by text, under the comms layer's opt-outs (decision
0032). Every invitation is also waiting in the person's portal, so an opt-out from both
channels still leaves them a way to answer. Each send is recorded as a message on the
household's record, including the ones not sent and why.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.comms.service import contact, may_reach, send
from upp.survey import standard as std

MIN_NPS = 10  # Net Promoter Score is shown from this many answers (ruling, decision 0039)
MIN_RATINGS = 5
WINDOW_DAYS = 90
OUTCOMES = {
    "recovery": (
        ("resolved", "Resolved, and they confirmed it"),
        ("reached", "Reached; still being resolved"),
        ("not_reached", "Could not reach them"),
    ),
    "review_invite": (
        ("invited", "Invited in person or by phone"),
        ("not_now", "Not the right moment"),
    ),
}
OUTCOME_WORDS = {k: w for pairs in OUTCOMES.values() for k, w in pairs}
FOLLOW_UP_WORDS = {"recovery": "Below the standard", "review_invite": "Invite a review"}
REASON_WORDS = {
    "move_in": "Move-in",
    "service": "Service request",
    "renewal": "Renewal",
    "pulse": "Quarterly",
    "annual": "Annual",
    "stay": "Guest stay",
    "manual": "Sent by the team",
}


def _floor(*words) -> None:
    """No question asks or states what fair housing law forbids (decision 0053)."""
    from upp.fairhousing.service import WordingHeld, floor

    try:
        floor(*words)
    except WordingHeld as held:
        raise SurveyRefused(str(held)) from None


class SurveyRefused(ValueError):
    """A change or a response the platform will not record, with the reason."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


# Building ------------------------------------------------------------------------------------


def _insert_survey(conn, property_id, kind, name, intro, audience="resident", revises=None):
    return _q(
        conn,
        "INSERT INTO survey.survey (property_id, kind, audience, name, intro, revises) "
        "VALUES (:p, :k, :a, :n, :i, :r) RETURNING id",
        p=property_id,
        k=kind,
        a=audience,
        n=name,
        i=intro,
        r=revises,
    ).scalar_one()


def _insert_question(conn, survey_id, position, q: dict) -> None:
    _q(
        conn,
        "INSERT INTO survey.question (survey_id, position, kind, prompt, hint, choices, "
        "required, standard, signature) VALUES (:s, :pos, :k, :p, :h, :c, :r, :st, :sg)",
        s=survey_id,
        pos=position,
        k=q["kind"],
        p=q["prompt"],
        h=q.get("hint"),
        c=list(q["choices"]) if q.get("choices") else None,
        r=q.get("required", True),
        st=q.get("standard"),
        sg=q.get("signature"),
    )


def adopt_standard(conn, property_id: uuid.UUID, community: str) -> int:
    """Put the standard set live at a property, for each kind it does not yet have."""
    have = set(
        _q(
            conn,
            "SELECT kind FROM survey.survey WHERE property_id = :p AND status <> 'retired'",
            p=property_id,
        ).scalars()
    )
    made = 0
    for s in std.STANDARD_SURVEYS:
        if s.kind in have:
            continue
        sid = _insert_survey(conn, property_id, s.kind, s.name, s.intro, s.audience)
        for i, q in enumerate(s.questions, start=1):
            _insert_question(
                conn,
                sid,
                i,
                {
                    "kind": q.kind,
                    "prompt": q.prompt.format(community=community),
                    "hint": q.hint,
                    "choices": q.choices,
                    "required": q.required,
                    "standard": q.standard,
                    "signature": q.signature,
                },
            )
        _q(
            conn,
            "UPDATE survey.survey SET status = 'live', published_at = clock_timestamp() "
            "WHERE id = :s",
            s=sid,
        )
        made += 1
    return made


def new_survey(conn, property_id: uuid.UUID, name: str) -> uuid.UUID:
    name = (name or "").strip()[:120]
    if not name:
        raise SurveyRefused("Please give the survey a name.")
    return _insert_survey(conn, property_id, "custom", name, None)


def survey(conn, survey_id: uuid.UUID) -> dict | None:
    r = _q(conn, "SELECT * FROM survey.survey WHERE id = :s", s=survey_id).mappings().one_or_none()
    return dict(r) if r else None


def questions(conn, survey_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM survey.question WHERE survey_id = :s ORDER BY position",
            s=survey_id,
        ).mappings()
    ]


def _draft(conn, survey_id) -> dict:
    s = survey(conn, survey_id)
    if s is None:
        raise SurveyRefused("That survey is not on this property's record.")
    if s["status"] != "draft":
        raise SurveyRefused("A published survey's words never change. Revise it instead.")
    return s


def save_words(conn, survey_id: uuid.UUID, name: str, intro: str | None) -> None:
    _draft(conn, survey_id)
    name = (name or "").strip()[:120]
    if not name:
        raise SurveyRefused("Please give the survey a name.")
    _q(
        conn,
        "UPDATE survey.survey SET name = :n, intro = :i WHERE id = :s",
        n=name,
        i=(intro or "").strip()[:600] or None,
        s=survey_id,
    )


def add_question(
    conn,
    survey_id: uuid.UUID,
    *,
    kind: str,
    prompt: str,
    hint: str | None = None,
    choices: str | None = None,
    required: bool = True,
    standard: str | int | None = None,
    signature: str | None = None,
) -> None:
    _draft(conn, survey_id)
    if kind not in std.QUESTION_WORDS:
        raise SurveyRefused("Please choose what kind of question it is.")
    prompt = (prompt or "").strip()
    if not prompt:
        raise SurveyRefused("A question needs its words.")
    if len(prompt) > 300:
        raise SurveyRefused("Please keep a question to 300 characters.")
    _floor(prompt, hint, choices)
    picks = None
    if kind == "choice":
        picks = [c.strip()[:120] for c in (choices or "").splitlines() if c.strip()]
        if not 2 <= len(picks) <= 8:
            raise SurveyRefused("A choice question needs from two to eight choices, one a line.")
    existing = questions(conn, survey_id)
    if kind == "nps" and any(q["kind"] == "nps" for q in existing):
        raise SurveyRefused("A survey asks the likely-to-recommend question once.")
    if len(existing) >= 40:
        raise SurveyRefused("A survey holds at most 40 questions.")
    try:
        st = int(standard) if standard not in (None, "") else None
    except (TypeError, ValueError):
        st = None
    _insert_question(
        conn,
        survey_id,
        len(existing) + 1,
        {
            "kind": kind,
            "prompt": prompt,
            "hint": (hint or "").strip()[:300] or None,
            "choices": picks,
            "required": required,
            "standard": st if st in std.STANDARD_WORDS else None,
            "signature": signature if signature in std.SIGNATURE_WORDS else None,
        },
    )


def move_question(conn, survey_id: uuid.UUID, question_id: uuid.UUID, step: int) -> None:
    _draft(conn, survey_id)
    qs = questions(conn, survey_id)
    ids = [q["id"] for q in qs]
    if question_id not in ids:
        raise SurveyRefused("That question is not on this survey.")
    i = ids.index(question_id)
    j = i + (1 if step > 0 else -1)
    if not 0 <= j < len(ids):
        return
    ids[i], ids[j] = ids[j], ids[i]
    _renumber(conn, ids)


def remove_question(conn, survey_id: uuid.UUID, question_id: uuid.UUID) -> None:
    _draft(conn, survey_id)
    _q(
        conn,
        "DELETE FROM survey.question WHERE id = :q AND survey_id = :s",
        q=question_id,
        s=survey_id,
    )
    _renumber(conn, [q["id"] for q in questions(conn, survey_id)])


def _renumber(conn, ids: list) -> None:
    for n, qid in enumerate(ids, start=1):
        _q(conn, "UPDATE survey.question SET position = :n WHERE id = :q", n=n, q=qid)


def publish(conn, survey_id: uuid.UUID) -> None:
    """Put a draft live. A triggered kind replaces the one live before it."""
    s = _draft(conn, survey_id)
    if not questions(conn, survey_id):
        raise SurveyRefused("Add at least one question before publishing.")
    if s["kind"] != "custom":
        _q(
            conn,
            "UPDATE survey.survey SET status = 'retired', retired_at = clock_timestamp() "
            "WHERE property_id = :p AND kind = :k AND status = 'live'",
            p=s["property_id"],
            k=s["kind"],
        )
    _q(
        conn,
        "UPDATE survey.survey SET status = 'live', published_at = clock_timestamp() WHERE id = :s",
        s=survey_id,
    )


def revise(conn, survey_id: uuid.UUID) -> uuid.UUID:
    """A draft copy of a published survey, to edit and publish in its place."""
    s = survey(conn, survey_id)
    if s is None or s["status"] == "draft":
        raise SurveyRefused("Only a published survey is revised; a draft is edited.")
    open_draft = _q(
        conn,
        "SELECT id FROM survey.survey WHERE revises = :s AND status = 'draft'",
        s=survey_id,
    ).scalar()
    if open_draft:
        return open_draft
    new = _insert_survey(
        conn, s["property_id"], s["kind"], s["name"], s["intro"], s["audience"], survey_id
    )
    for q in questions(conn, survey_id):
        _insert_question(conn, new, q["position"], q)
    return new


def retire(conn, survey_id: uuid.UUID) -> None:
    s = survey(conn, survey_id)
    if s is None or s["status"] != "live":
        raise SurveyRefused("Only a live survey is retired.")
    _q(
        conn,
        "UPDATE survey.survey SET status = 'retired', retired_at = clock_timestamp() WHERE id = :s",
        s=survey_id,
    )


def discard(conn, survey_id: uuid.UUID) -> None:
    _draft(conn, survey_id)
    _q(conn, "DELETE FROM survey.survey WHERE id = :s", s=survey_id)


SURVEYS_SQL = """
SELECT s.*,
       (SELECT count(*) FROM survey.question q WHERE q.survey_id = s.id) AS question_count,
       (SELECT count(*) FROM survey.invitation i WHERE i.survey_id = s.id) AS sent,
       (SELECT count(*) FROM survey.response r WHERE r.survey_id = s.id) AS answered,
       (SELECT d.id FROM survey.survey d WHERE d.revises = s.id AND d.status = 'draft')
           AS draft_revision
  FROM survey.survey s
 WHERE s.property_id = :p AND s.status <> 'retired' AND s.kind <> 'poll'
 ORDER BY array_position(ARRAY['move_in', 'service', 'renewal', 'pulse', 'annual', 'stay',
          'custom'], s.kind), s.status DESC, s.created_at
"""


def surveys(conn, property_id: uuid.UUID) -> list[dict]:
    return [dict(r) for r in _q(conn, SURVEYS_SQL, p=property_id).mappings()]


# Sending -------------------------------------------------------------------------------------


@dataclass
class Sent:
    invitation_id: uuid.UUID
    token: str
    delivery: str
    reason: str | None


def _link(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/s/{token}"


def _channel(s: Session, party_id: uuid.UUID) -> str | None:
    """Email where they have an address and allow surveys by email, else text."""
    for ch in ("email", "sms"):
        if contact(s, party_id, ch) and may_reach(s, party_id, "survey", ch):
            return ch
    return None


def invite(
    s: Session,
    sender: Sender,
    *,
    survey_row: dict,
    community: str,
    agreement_id: uuid.UUID | None,
    party_id: uuid.UUID,
    given_name: str | None,
    reason: str,
    subject_key: str,
    subject_id: uuid.UUID | None,
    today: date,
    base_url: str,
) -> Sent:
    """One person's invitation: a fresh link, sent by the channel they allow, recorded on
    their household's record, and waiting in their portal."""
    token = secrets.token_urlsafe(24)
    open_days = std.OPEN_DAYS_SERVICE if reason == "service" else std.OPEN_DAYS
    link = _link(base_url, token)
    channel = _channel(s, party_id)
    hello = f"{given_name}, " if given_name else ""
    message_id, delivery, why = None, "portal", None
    if channel is None:
        why = "No email or mobile number they allow surveys on; waiting in their portal"
    else:
        if channel == "sms":
            body = (
                f"{hello}{survey_row['name']}: a few questions from the {community} team, "
                f"two minutes at most. {link} Reply STOP to stop texts."
            )
        else:
            body = (
                f"{hello}\n\n{survey_row['intro'] or 'A few questions, two minutes at most.'}"
                f"\n\n{link}\n\nThe link is open until "
                f"{(today + timedelta(days=open_days)):%B} "
                f"{(today + timedelta(days=open_days)).day}. You can also answer in your "
                f"portal.\n\nThe {community} team"
            )
        result = send(
            s,
            sender,
            property_id=survey_row["property_id"],
            agreement_id=agreement_id,
            party_id=party_id,
            channel=channel,
            purpose="survey",
            body=body,
            subject=survey_row["name"] if channel == "email" else None,
        )
        message_id, delivery, why = result.id, result.status, result.reason
    iid = s.execute(
        text(
            "INSERT INTO survey.invitation (survey_id, property_id, agreement_id, party_id, "
            "reason, subject_key, subject_id, token_hash, channel, message_id, delivery, "
            "delivery_reason, expires_on) VALUES (:s, :p, :a, :party, :r, :k, :sid, :h, "
            "CAST(:ch AS identity.channel), :m, :d, :why, :exp) RETURNING id"
        ),
        {
            "s": survey_row["id"],
            "p": survey_row["property_id"],
            "a": agreement_id,
            "party": party_id,
            "r": reason,
            "k": subject_key,
            "sid": subject_id,
            "h": token_hash(token),
            "ch": channel,
            "m": message_id,
            "d": delivery,
            "why": why,
            "exp": today + timedelta(days=open_days),
        },
    ).scalar_one()
    return Sent(iid, token, delivery, why)


# Who is owed a survey today, by reason. Each row: agreement, person, subject key, subject.
LESSEES = """
SELECT a.id AS agreement_id, ap.party_id, coalesce(p.preferred_name, p.given_name) AS given
  FROM agreement.agreement a
  JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee'
       AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date)
  JOIN identity.party p ON p.id = ap.party_id
 WHERE a.property_id = :p AND a.status NOT IN ('ended', 'cancelled')
   AND EXISTS (SELECT 1 FROM agreement.agreement_space x WHERE x.agreement_id = a.id)
"""

# When a household's residency began: its move-in, else its first term, else activation.
SINCE = """coalesce((SELECT m.occurs_on FROM agreement.move_event m
                  WHERE m.agreement_id = a.id AND m.kind = 'move_in'),
                (SELECT lower(t.term) FROM agreement.term_version t
                  WHERE t.agreement_id = a.id AND t.version = 1),
                a.activated_at::date)"""

MOVE_IN_SQL = f"""
SELECT l.*, a.id::text AS subject_key, NULL::uuid AS subject_id FROM ({LESSEES}) l
  JOIN agreement.agreement a ON a.id = l.agreement_id
 WHERE {SINCE}
       BETWEEN CAST(:today AS date) - :last AND CAST(:today AS date) - :first
"""

SERVICE_SQL = """
SELECT i.agreement_id, coalesce(lessee.party_id, first.party_id) AS party_id,
       coalesce(lessee.given, first.given) AS given, i.id::text AS subject_key,
       i.id AS subject_id
  FROM service.service_issue i
  LEFT JOIN LATERAL (SELECT ap.party_id, coalesce(p.preferred_name, p.given_name) AS given
                       FROM agreement.agreement_party ap JOIN identity.party p
                         ON p.id = ap.party_id
                      WHERE ap.agreement_id = i.agreement_id AND ap.role = 'lessee'
                        AND ap.party_id = i.party_id) lessee ON true
  LEFT JOIN LATERAL (SELECT ap.party_id, coalesce(p.preferred_name, p.given_name) AS given
                       FROM agreement.agreement_party ap JOIN identity.party p
                         ON p.id = ap.party_id
                      WHERE ap.agreement_id = i.agreement_id AND ap.role = 'lessee'
                      ORDER BY ap.id LIMIT 1) first ON true
 WHERE i.property_id = :p AND i.status = 'resolved' AND i.agreement_id IS NOT NULL
   AND i.resolved_at >= :since
   AND coalesce(lessee.party_id, first.party_id) IS NOT NULL
"""

RENEWAL_SQL = f"""
SELECT l.*, l.agreement_id::text || ':' || t.ends::text AS subject_key,
       NULL::uuid AS subject_id
  FROM ({LESSEES}) l
  JOIN LATERAL (SELECT upper(tv.term) AS ends FROM agreement.term_version tv
                 WHERE tv.agreement_id = l.agreement_id AND NOT tv.month_to_month
                   AND NOT upper_inf(tv.term)
                 ORDER BY tv.version DESC LIMIT 1) t ON true
 WHERE t.ends BETWEEN CAST(:today AS date) + :last AND CAST(:today AS date) + :first
"""

QUARTER_SQL = f"""
SELECT l.*, :key AS subject_key, NULL::uuid AS subject_id FROM ({LESSEES}) l
  JOIN agreement.agreement a ON a.id = l.agreement_id
 WHERE coalesce({SINCE}, CAST(:today AS date)) <= CAST(:today AS date) - :new
"""


def _recent(s: Session, party_id: uuid.UUID, days: int, today: date) -> bool:
    return bool(
        s.execute(
            text(
                # A poll is one tap and never counts toward the gap (ruling, decision 0045).
                "SELECT EXISTS (SELECT 1 FROM survey.invitation WHERE party_id = :p "
                "AND created_at >= :since AND reason <> 'poll')"
            ),
            {
                "p": party_id,
                "since": datetime.combine(today - timedelta(days=days), datetime.min.time(), UTC),
            },
        ).scalar()
    )


def _already(s: Session, party_id, reason, key) -> bool:
    return bool(
        s.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM survey.invitation WHERE party_id = :p "
                "AND reason = :r AND subject_key = :k)"
            ),
            {"p": party_id, "r": reason, "k": key},
        ).scalar()
    )


def _live(s: Session, property_id, kind) -> dict | None:
    r = (
        s.execute(
            text(
                "SELECT * FROM survey.survey WHERE property_id = :p AND kind = :k "
                "AND status = 'live'"
            ),
            {"p": property_id, "k": kind},
        )
        .mappings()
        .one_or_none()
    )
    return dict(r) if r else None


@dataclass
class Run:
    sent: int = 0
    portal_only: int = 0
    waiting: int = 0  # owed, but surveyed too recently; picked up on a later run
    by_reason: dict | None = None


def quarter_key(today: date) -> tuple[str, str] | None:
    """The quarter's survey (annual in the first quarter, else the quarterly one), once its
    sending window has opened."""
    q = (today.month - 1) // 3 + 1
    if (today.month - 1) % 3 + 1 < std.PULSE_FROM_MONTH:
        return None
    kind = "annual" if q == std.ANNUAL_QUARTER else "pulse"
    return kind, f"{today.year}-Q{q}"


def run_due(
    s: Session,
    sender: Sender,
    *,
    property_id: uuid.UUID,
    community: str,
    time_zone: str,
    base_url: str,
    today: date | None = None,
) -> Run:
    """Send every survey owed at a property today. Safe to run as often as wanted: an
    invitation is recorded once per person, reason and subject."""
    tz = ZoneInfo(time_zone)
    today = today or datetime.now(tz).date()
    run = Run(by_reason={})
    plans: list[tuple[str, str, str, dict]] = []
    if (sv := _live(s, property_id, "move_in")) is not None:
        rows = s.execute(
            text(MOVE_IN_SQL),
            {
                "p": property_id,
                "today": today,
                "first": std.MOVE_IN_DAY,
                "last": std.MOVE_IN_LAST_DAY,
            },
        ).mappings()
        plans += [("move_in", "move_in", sv, dict(r)) for r in rows]  # type: ignore[misc]
    if (sv := _live(s, property_id, "service")) is not None:
        since = datetime.now(UTC) - timedelta(hours=std.SERVICE_WITHIN_HOURS)
        rows = s.execute(text(SERVICE_SQL), {"p": property_id, "since": since}).mappings()
        plans += [("service", "service", sv, dict(r)) for r in rows]  # type: ignore[misc]
    if (sv := _live(s, property_id, "renewal")) is not None:
        rows = s.execute(
            text(RENEWAL_SQL),
            {
                "p": property_id,
                "today": today,
                "first": std.RENEWAL_DAYS_BEFORE,
                "last": std.RENEWAL_LAST_DAY,
            },
        ).mappings()
        plans += [("renewal", "renewal", sv, dict(r)) for r in rows]  # type: ignore[misc]
    if (qk := quarter_key(today)) and (sv := _live(s, property_id, qk[0])) is not None:
        rows = s.execute(
            text(QUARTER_SQL),
            {"p": property_id, "today": today, "key": qk[1], "new": std.NEW_RESIDENT_DAYS},
        ).mappings()
        plans += [(qk[0], qk[0], sv, dict(r)) for r in rows]  # type: ignore[misc]

    for reason, _kind, sv, r in plans:  # type: ignore[misc]
        if _already(s, r["party_id"], reason, r["subject_key"]):
            continue
        gap = std.GAP_DAYS_SERVICE if reason == "service" else std.GAP_DAYS
        if _recent(s, r["party_id"], gap, today):
            run.waiting += 1
            continue
        out = invite(
            s,
            sender,
            survey_row=sv,
            community=community,
            agreement_id=r["agreement_id"],
            party_id=r["party_id"],
            given_name=r["given"],
            reason=reason,
            subject_key=r["subject_key"],
            subject_id=r["subject_id"],
            today=today,
            base_url=base_url,
        )
        if out.delivery in ("portal", "suppressed"):
            run.portal_only += 1
        else:
            run.sent += 1
        run.by_reason[reason] = run.by_reason.get(reason, 0) + 1
    return run


def send_custom(
    s: Session,
    sender: Sender,
    *,
    survey_id: uuid.UUID,
    community: str,
    base_url: str,
    today: date,
) -> Run:
    """A survey of the team's own, to every current household, once each."""
    sv = survey(s.connection(), survey_id)
    if sv is None or sv["kind"] != "custom" or sv["status"] != "live":
        raise SurveyRefused("Only a live survey of your own is sent by hand.")
    run = Run(by_reason={})
    for r in s.execute(text(LESSEES), {"p": sv["property_id"]}).mappings():
        key = str(survey_id)
        if _already(s, r["party_id"], "manual", key):
            continue
        out = invite(
            s,
            sender,
            survey_row=sv,
            community=community,
            agreement_id=r["agreement_id"],
            party_id=r["party_id"],
            given_name=r["given"],
            reason="manual",
            subject_key=key,
            subject_id=None,
            today=today,
            base_url=base_url,
        )
        if out.delivery in ("portal", "suppressed"):
            run.portal_only += 1
        else:
            run.sent += 1
    return run


# Answering -----------------------------------------------------------------------------------

REFUSALS = {
    "survey_unknown": "This survey link is not one we recognize.",
    "survey_answered": "This survey has already been answered. Thank you.",
    "survey_expired": "This survey has closed. Thank you all the same.",
    "survey_incomplete": "Please answer each question marked as needed.",
    "survey_invalid": "One of the answers was not one of the choices. Please try again.",
}


def _refusal(err) -> SurveyRefused:
    words = str(getattr(err, "orig", err))
    for key, message in REFUSALS.items():
        if key in words:
            return SurveyRefused(message)
    raise err


def open_link(s: Session, token: str) -> dict | None:
    out = s.execute(text("SELECT survey.open_link(:h)"), {"h": token_hash(token)}).scalar()
    if out:
        out["expires_on"] = date.fromisoformat(out["expires_on"])
    return out


def submit_link(s: Session, token: str, answers: dict) -> uuid.UUID:
    import json

    from sqlalchemy.exc import DBAPIError

    try:
        with s.begin_nested():
            return s.execute(
                text("SELECT survey.submit_link(:h, CAST(:a AS jsonb))"),
                {"h": token_hash(token), "a": json.dumps(answers)},
            ).scalar_one()
    except DBAPIError as err:
        raise _refusal(err) from None


def submit_mine(s: Session, invitation_id: uuid.UUID, answers: dict) -> uuid.UUID:
    import json

    from sqlalchemy.exc import DBAPIError

    try:
        with s.begin_nested():
            return s.execute(
                text("SELECT survey.submit_mine(:i, CAST(:a AS jsonb))"),
                {"i": invitation_id, "a": json.dumps(answers)},
            ).scalar_one()
    except DBAPIError as err:
        raise _refusal(err) from None


def answers_from_form(form: dict, qs: list[dict]) -> dict:
    """The posted form's answers, by question id, as the database expects them."""
    out = {}
    for q in qs:
        v = (form.get(f"q_{q['id']}") or "").strip()
        if v:
            out[str(q["id"])] = v
    return out


def my_open(s: Session, party_id: uuid.UUID, today: date) -> list[dict]:
    """Invitations waiting for this person in their portal."""
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT i.id, i.expires_on, i.reason, s.name, s.intro, s.kind "
                "FROM survey.invitation i JOIN survey.survey s ON s.id = i.survey_id "
                "WHERE i.party_id = :p AND i.expires_on >= :t "
                "AND (s.kind <> 'poll' OR s.status = 'live') AND NOT EXISTS (SELECT 1 "
                "FROM survey.response r WHERE r.invitation_id = i.id) "
                "ORDER BY i.created_at DESC"
            ),
            {"p": party_id, "t": today},
        ).mappings()
    ]


def my_invitation(s: Session, invitation_id: uuid.UUID, party_id: uuid.UUID) -> dict | None:
    r = (
        s.execute(
            text(
                "SELECT i.*, s.name, s.intro, s.kind, s.status AS survey_status, "
                "EXISTS (SELECT 1 FROM survey.response r WHERE r.invitation_id = i.id) "
                "AS answered FROM survey.invitation i "
                "JOIN survey.survey s ON s.id = i.survey_id WHERE i.id = :i AND i.party_id = :p"
            ),
            {"i": invitation_id, "p": party_id},
        )
        .mappings()
        .one_or_none()
    )
    return dict(r) if r else None


# Follow-ups ----------------------------------------------------------------------------------

FOLLOW_UPS_SQL = """
SELECT f.*, concat_ws(' ', p.given_name, p.family_name) AS person,
       concat_ws(' ', h.given_name, h.family_name) AS helper,
       (SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp
           ON sp.id = x.space_id WHERE x.agreement_id = f.agreement_id ORDER BY sp.code
           LIMIT 1) AS site,
       s.name AS survey_name, i.reason AS survey_reason
  FROM survey.follow_up f
  JOIN identity.party p ON p.id = f.party_id
  LEFT JOIN identity.party h ON h.id = f.for_party
  JOIN survey.response r ON r.id = f.response_id
  JOIN survey.invitation i ON i.id = r.invitation_id
  JOIN survey.survey s ON s.id = r.survey_id
 WHERE f.property_id = ANY(:props) AND (:all OR f.closed_at IS NULL)
 ORDER BY f.closed_at IS NOT NULL, f.kind, f.due_at
 LIMIT :n
"""


def follow_ups(s: Session, props: list, *, open_only: bool = True, limit: int = 50) -> list[dict]:
    now = datetime.now(UTC)
    rows = [
        dict(r)
        for r in s.execute(
            text(FOLLOW_UPS_SQL), {"props": props, "all": not open_only, "n": limit}
        ).mappings()
    ]
    for r in rows:
        r["late"] = r["closed_at"] is None and r["due_at"] < now
    return rows


def close_follow_up(conn, follow_up_id: uuid.UUID, outcome: str, note: str | None) -> dict:
    f = (
        _q(conn, "SELECT * FROM survey.follow_up WHERE id = :f", f=follow_up_id)
        .mappings()
        .one_or_none()
    )
    if f is None:
        raise SurveyRefused("That follow-up is not on this property's record.")
    if f["closed_at"] is not None:
        raise SurveyRefused("This follow-up is already closed.")
    if outcome not in dict(OUTCOMES[f["kind"]]):
        raise SurveyRefused("Please choose what happened.")
    note = (note or "").strip()[:2000] or None
    if f["kind"] == "recovery" and not note:
        raise SurveyRefused("Please note what you did, in a sentence.")
    _q(
        conn,
        "UPDATE survey.follow_up SET closed_at = clock_timestamp(), closed_by = "
        "governance.current_actor(), outcome = :o, note = :n WHERE id = :f",
        o=outcome,
        n=note,
        f=follow_up_id,
    )
    return dict(f)


# Results -------------------------------------------------------------------------------------


def nps_of(scores: list[int]) -> int | None:
    if len(scores) < MIN_NPS:
        return None
    promoters = sum(1 for x in scores if x >= 9)
    detractors = sum(1 for x in scores if x <= 6)
    return round(100 * (promoters - detractors) / len(scores))


def summary(s: Session, props: list, today: date, days: int = WINDOW_DAYS) -> dict:
    since = datetime.combine(today - timedelta(days=days), datetime.min.time(), UTC)
    row = (
        s.execute(
            text(
                "SELECT (SELECT count(*) FROM survey.invitation WHERE property_id = ANY(:p) "
                "  AND created_at >= :since AND reason <> 'poll') AS invited, "
                "(SELECT count(*) FROM survey.response r JOIN survey.invitation i "
                "  ON i.id = r.invitation_id WHERE r.property_id = ANY(:p) "
                "  AND i.created_at >= :since AND i.reason <> 'poll') AS answered_of_invited, "
                "(SELECT count(*) FROM survey.response r JOIN survey.invitation i "
                "  ON i.id = r.invitation_id WHERE r.property_id = ANY(:p) "
                "  AND r.submitted_at >= :since AND i.reason <> 'poll') AS responses, "
                "(SELECT count(*) FROM survey.follow_up WHERE property_id = ANY(:p) "
                "  AND closed_at IS NULL AND kind = 'recovery') AS open_recovery, "
                "(SELECT count(*) FROM survey.follow_up WHERE property_id = ANY(:p) "
                "  AND closed_at IS NULL AND kind = 'recovery' AND due_at < now()) "
                "  AS late_recovery, "
                "(SELECT count(*) FROM survey.follow_up WHERE property_id = ANY(:p) "
                "  AND closed_at IS NULL AND kind = 'review_invite') AS ready_to_invite"
            ),
            {"p": props, "since": since},
        )
        .mappings()
        .one()
    )
    scores = list(
        s.execute(
            text(
                "SELECT a.score FROM survey.answer a JOIN survey.question q "
                "ON q.id = a.question_id JOIN survey.response r ON r.id = a.response_id "
                "WHERE a.property_id = ANY(:p) AND q.kind = 'nps' AND r.submitted_at >= :since"
            ),
            {"p": props, "since": since},
        ).scalars()
    )
    ratings = list(
        s.execute(
            text(
                "SELECT a.score FROM survey.answer a JOIN survey.question q "
                "ON q.id = a.question_id JOIN survey.response r ON r.id = a.response_id "
                "WHERE a.property_id = ANY(:p) AND q.kind = 'csat' AND r.submitted_at >= :since"
            ),
            {"p": props, "since": since},
        ).scalars()
    )
    # Confirmed satisfaction: "Is it resolved to your satisfaction?", the first yes or no on
    # the service survey (D12 §05, 95% or higher).
    confirmed = list(
        s.execute(
            text(
                "SELECT DISTINCT ON (r.id) a.yes FROM survey.response r "
                "JOIN survey.survey sv ON sv.id = r.survey_id AND sv.kind = 'service' "
                "JOIN survey.answer a ON a.response_id = r.id "
                "JOIN survey.question q ON q.id = a.question_id AND q.kind = 'confirm' "
                "WHERE r.property_id = ANY(:p) AND r.submitted_at >= :since "
                "ORDER BY r.id, q.position"
            ),
            {"p": props, "since": since},
        ).scalars()
    )
    return {
        "days": days,
        "invited": row["invited"],
        "responses": row["responses"],
        "rate": (100 * row["answered_of_invited"] / row["invited"]) if row["invited"] else None,
        "nps": nps_of(scores),
        "nps_n": len(scores),
        "csat": (100 * sum(1 for x in ratings if x >= 4) / len(ratings))
        if len(ratings) >= MIN_RATINGS
        else None,
        "csat_n": len(ratings),
        "confirmed": (100 * sum(1 for x in confirmed if x) / len(confirmed))
        if len(confirmed) >= MIN_RATINGS
        else None,
        "confirmed_n": len(confirmed),
        "open_recovery": row["open_recovery"],
        "late_recovery": row["late_recovery"],
        "ready_to_invite": row["ready_to_invite"],
    }


RESPONSES_SQL = """
SELECT r.*, s.name AS survey_name, s.kind AS survey_kind, i.reason,
       concat_ws(' ', p.given_name, p.family_name) AS person,
       (SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp
           ON sp.id = x.space_id WHERE x.agreement_id = r.agreement_id ORDER BY sp.code
           LIMIT 1) AS site,
       (SELECT a.score FROM survey.answer a JOIN survey.question q ON q.id = a.question_id
         WHERE a.response_id = r.id AND q.kind = 'nps') AS nps,
       (SELECT round(avg(a.score), 1) FROM survey.answer a JOIN survey.question q
           ON q.id = a.question_id WHERE a.response_id = r.id AND q.kind = 'csat') AS rating,
       (SELECT bool_and(a.yes) FROM survey.answer a WHERE a.response_id = r.id
           AND a.yes IS NOT NULL) AS all_yes,
       (SELECT string_agg(a.words, ' / ' ORDER BY q.position) FROM survey.answer a
          JOIN survey.question q ON q.id = a.question_id WHERE a.response_id = r.id
           AND a.words IS NOT NULL) AS words,
       (SELECT f.kind FROM survey.follow_up f WHERE f.response_id = r.id
         ORDER BY f.kind LIMIT 1) AS follow_up
  FROM survey.response r
  JOIN survey.survey s ON s.id = r.survey_id
  JOIN survey.invitation i ON i.id = r.invitation_id
  JOIN identity.party p ON p.id = r.party_id
 WHERE r.property_id = ANY(:props) AND s.kind <> 'poll' AND (CAST(:agreement AS uuid) IS NULL
       OR r.agreement_id = CAST(:agreement AS uuid))
 ORDER BY r.submitted_at DESC
 LIMIT :n
"""


def responses(
    s: Session, props: list, *, agreement_id: uuid.UUID | None = None, limit: int = 30
) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(RESPONSES_SQL),
            {"props": props, "agreement": agreement_id, "n": limit},
        ).mappings()
    ]


def response_detail(s: Session, response_id: uuid.UUID) -> dict | None:
    head = (
        s.execute(
            text(
                "SELECT r.*, s.name AS survey_name, s.kind AS survey_kind, i.reason, "
                "i.channel, i.created_at AS invited_at, "
                "concat_ws(' ', p.given_name, p.family_name) AS person FROM survey.response r "
                "JOIN survey.survey s ON s.id = r.survey_id JOIN survey.invitation i "
                "ON i.id = r.invitation_id JOIN identity.party p ON p.id = r.party_id "
                "WHERE r.id = :r"
            ),
            {"r": response_id},
        )
        .mappings()
        .one_or_none()
    )
    if head is None:
        return None
    out = dict(head)
    out["answers"] = [
        dict(a)
        for a in s.execute(
            text(
                "SELECT q.position, q.kind, q.prompt, q.standard, q.signature, a.score, a.yes, "
                "a.choice, a.words FROM survey.question q LEFT JOIN survey.answer a "
                "ON a.question_id = q.id AND a.response_id = :r WHERE q.survey_id = :s "
                "ORDER BY q.position"
            ),
            {"r": response_id, "s": out["survey_id"]},
        ).mappings()
    ]
    out["follow_ups"] = [
        dict(f)
        for f in s.execute(
            text("SELECT * FROM survey.follow_up WHERE response_id = :r ORDER BY kind"),
            {"r": response_id},
        ).mappings()
    ]
    return out
