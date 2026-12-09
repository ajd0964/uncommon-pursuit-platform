"""Polls (decision 0045): one question, sent once to a group the team picks, with live
results.

A poll is a survey of kind 'poll' with exactly one question, a choice of two to eight
answers or a yes or no. It is drafted, then sent: sending publishes it, records who it asked
and when it closes, and gives each person their own link. Households hear it by the channel
the team picks (text or email), recorded as a broadcast; anyone that channel cannot reach,
or who opted out of surveys on it, finds it in their portal instead. The team is polled in
the console. A household asked by text may answer by replying with a number.

A poll asks an opinion, not how we did: answers open no follow-up and are kept out of the
satisfaction measures on the Surveys screen.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.broadcast import Audience, audience
from upp.comms.providers import Sender
from upp.comms.service import LONGEST_TEXT, Refused, contact, may_reach, send
from upp.survey.service import SurveyRefused, _floor, _link, token_hash

LONGEST_OPEN_DAYS = 60  # ruling, decision 0045: a poll is open at most this long
DEFAULT_OPEN_DAYS = 7  # ruling, decision 0045: the close date the form suggests
MIN_SHOWN = 5  # ruling, decision 0045: results are shown to respondents from this many answers
CHANNELS = (("sms", "Text"), ("email", "Email"), ("portal", "Portal only"))
CHANNEL_WORDS = dict(CHANNELS)
ASKS = (("choice", "Choose one"), ("confirm", "Yes or no"))
ASK_WORDS = dict(ASKS)
VIA_WORDS = {"link": "Link", "portal": "Portal", "text": "Text reply"}


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def _choices(raw) -> list[str]:
    if isinstance(raw, str):
        raw = raw.replace("\r", "").split("\n")
    out: list[str] = []
    for c in raw or []:
        c = " ".join(c.split())
        if c and c not in out:
            out.append(c)
    return out


def _check(question: str, ask: str, choices: list[str]) -> None:
    if not question or len(question) > 300:
        raise SurveyRefused("Write the question, in 300 characters or fewer.")
    if ask not in ASK_WORDS:
        raise SurveyRefused("Choose how people answer: choose one, or yes or no.")
    if ask == "choice":
        if not 2 <= len(choices) <= 8:
            raise SurveyRefused("Give two to eight choices, one to a line.")
        if any(len(c) > 120 for c in choices):
            raise SurveyRefused("Keep each choice to 120 characters or fewer.")


def _name(question: str) -> str:
    return question if len(question) <= 120 else question[:119].rstrip() + "…"


def save_draft(
    conn,
    property_id: uuid.UUID,
    *,
    question: str,
    ask: str,
    choices,
    audience_kind: str = "resident",
    poll_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """A new draft, or the draft's question rewritten. Nothing is sent."""
    question, picks = " ".join((question or "").split()), _choices(choices)
    _check(question, ask, picks)
    _floor(question, *picks)
    if audience_kind not in ("resident", "team"):
        raise SurveyRefused("Choose who the poll is for.")
    if poll_id is None:
        poll_id = _q(
            conn,
            "INSERT INTO survey.survey (property_id, kind, audience, name) "
            "VALUES (:p, 'poll', :a, :n) RETURNING id",
            p=property_id,
            a=audience_kind,
            n=_name(question),
        ).scalar_one()
    else:
        row = poll(conn, poll_id)
        if row is None or row["property_id"] != property_id:
            raise SurveyRefused("No such poll at this community.")
        if row["status"] != "draft":
            raise SurveyRefused("A sent poll never changes. Start a new one instead.")
        if row["audience"] != audience_kind:
            # Who a poll is for is fixed at its first save; a draft is cheap to start again.
            _q(conn, "DELETE FROM survey.survey WHERE id = :s", s=poll_id)
            return save_draft(
                conn,
                property_id,
                question=question,
                ask=ask,
                choices=picks,
                audience_kind=audience_kind,
            )
        _q(conn, "UPDATE survey.survey SET name = :n WHERE id = :s", n=_name(question), s=poll_id)
        _q(conn, "DELETE FROM survey.question WHERE survey_id = :s", s=poll_id)
    _q(
        conn,
        "INSERT INTO survey.question (survey_id, position, kind, prompt, choices, required) "
        "VALUES (:s, 1, :k, :p, :c, true)",
        s=poll_id,
        k=ask,
        p=question,
        c=picks if ask == "choice" else None,
    )
    return poll_id


def discard(conn, poll_id: uuid.UUID) -> None:
    row = poll(conn, poll_id)
    if row is None or row["status"] != "draft":
        raise SurveyRefused("Only a draft poll can be discarded.")
    _q(conn, "DELETE FROM survey.survey WHERE id = :s", s=poll_id)


def team_audience(s: Session, property_id: uuid.UUID) -> Audience:
    rows = [
        dict(r)
        for r in s.execute(
            text(
                "SELECT DISTINCT ON (r.party_id) NULL::uuid AS agreement_id, r.party_id, "
                "NULL::text AS site FROM identity.party_role r WHERE r.entity_id = :p "
                "AND r.role = 'team_member' AND r.valid @> now() ORDER BY r.party_id"
            ),
            {"p": property_id},
        ).mappings()
    ]
    return Audience("team", "The community's team", rows)


def who(s: Session, property_id: uuid.UUID, audience_kind: str, key: str, sites: str = ""):
    """The people a poll would ask, one row per person."""
    if audience_kind == "team":
        return team_audience(s, property_id)
    try:
        aud = audience(s, property_id, key, sites)
    except Refused as e:
        raise SurveyRefused("Choose who the poll is for.") from e
    seen: set = set()
    aud.people = [r for r in aud.people if not (r["party_id"] in seen or seen.add(r["party_id"]))]
    return aud


def text_body(community: str, question: str, ask: str, choices: list[str], link: str) -> str:
    """The text a household receives: reply with a number, or answer at the link."""
    picks = ["Yes", "No"] if ask == "confirm" else choices
    numbered = ", ".join(f"{i} for {c}" for i, c in enumerate(picks, 1))
    body = (
        f"{community} poll: {question} Reply {numbered}, or answer here: {link} "
        "Reply STOP to stop texts."
    )
    if len(body) > LONGEST_TEXT:
        body = f"{community} poll: {question} Answer here: {link} Reply STOP to stop texts."
    return body


def email_body(community: str, given: str | None, question: str, link: str, closes_on: date) -> str:
    hello = f"{given},\n\n" if given else ""
    return (
        f"{hello}One question from the {community} team:\n\n{question}\n\n{link}\n\n"
        f"The poll is open until {closes_on:%B} {closes_on.day}. You can also answer in "
        f"your portal.\n\nThe {community} team"
    )


@dataclass
class Sent:
    asked: int
    by_message: int
    portal_only: int
    tokens: dict = field(default_factory=dict)  # person -> link token, for the demonstration


def send_poll(
    s: Session,
    sender: Sender,
    *,
    poll_id: uuid.UUID,
    property_id: uuid.UUID,
    community: str,
    audience_key: str,
    sites: str = "",
    channel: str,
    closes_on: date | None,
    show_results: bool,
    today: date,
    base_url: str,
) -> Sent:
    conn = s.connection()
    row = poll(conn, poll_id)
    if row is None or row["property_id"] != property_id:
        raise SurveyRefused("No such poll at this community.")
    if row["status"] != "draft":
        raise SurveyRefused("This poll has already been sent.")
    q = question_of(conn, poll_id)
    if q is None:
        raise SurveyRefused("Write the question first.")
    if closes_on is None or not today <= closes_on <= today + timedelta(days=LONGEST_OPEN_DAYS):
        raise SurveyRefused(
            f"Choose a closing date from today to {LONGEST_OPEN_DAYS} days from today."
        )
    team = row["audience"] == "team"
    if team:
        channel = "portal"
    elif channel not in CHANNEL_WORDS:
        raise SurveyRefused("Choose how households hear of it.")
    aud = who(s, property_id, row["audience"], "team" if team else audience_key, sites)
    if not aud.people:
        raise SurveyRefused("Nobody is in that group.")

    broadcast_id = None
    if channel in ("sms", "email"):
        broadcast_id = _q(
            conn,
            "INSERT INTO comms.broadcast (property_id, channel, purpose, audience, "
            "audience_label, subject, body) VALUES (:p, CAST(:c AS identity.channel), "
            "'survey', :k, :l, :sub, :b) RETURNING id",
            p=property_id,
            c=channel,
            k=aud.key,
            l=aud.label,
            sub=f"A question from {community}" if channel == "email" else None,
            b=f"Poll: {q['prompt']} (each person receives their own link)",
        ).scalar_one()
    _q(
        conn,
        "UPDATE survey.survey SET status = 'live', published_at = clock_timestamp(), "
        "closes_on = :c, show_results = :r, audience_key = :k, audience_label = :l, "
        "broadcast_id = :b WHERE id = :s",
        c=closes_on,
        r=show_results,
        k=aud.key,
        l=aud.label,
        b=broadcast_id,
        s=poll_id,
    )

    given = {
        r["id"]: r["given"]
        for r in s.execute(
            text(
                "SELECT id, coalesce(preferred_name, given_name) AS given FROM identity.party "
                "WHERE id = ANY(:ids)"
            ),
            {"ids": [r["party_id"] for r in aud.people]},
        ).mappings()
    }
    by_message = portal_only = 0
    tokens: dict = {}
    for person in aud.people:
        token = secrets.token_urlsafe(24)
        link = _link(base_url, token)
        message_id, delivery, why, used = None, "portal", None, None
        if team:
            why = "Asked in the team console"
        elif channel == "portal":
            why = "Sent to the portal only"
        elif contact(s, person["party_id"], channel) is None:
            why = f"No {CHANNEL_WORDS[channel].lower()} contact; waiting in their portal"
        elif not may_reach(s, person["party_id"], "survey", channel):
            why = "Opted out of surveys on this channel; waiting in their portal"
        else:
            body = (
                text_body(community, q["prompt"], q["kind"], q["choices"] or [], link)
                if channel == "sms"
                else email_body(
                    community, given.get(person["party_id"]), q["prompt"], link, closes_on
                )
            )
            result = send(
                s,
                sender,
                property_id=property_id,
                agreement_id=person["agreement_id"],
                party_id=person["party_id"],
                channel=channel,
                purpose="survey",
                body=body,
                subject=f"A question from {community}" if channel == "email" else None,
                broadcast_id=broadcast_id,
            )
            message_id, delivery, why, used = result.id, result.status, result.reason, channel
        _q(
            conn,
            "INSERT INTO survey.invitation (survey_id, property_id, agreement_id, party_id, "
            "reason, subject_key, token_hash, channel, message_id, delivery, delivery_reason, "
            "expires_on) VALUES (:s, :p, :a, :party, 'poll', :k, :h, "
            "CAST(:ch AS identity.channel), :m, :d, :why, :exp)",
            s=poll_id,
            p=property_id,
            a=person["agreement_id"],
            party=person["party_id"],
            k=str(poll_id),
            h=token_hash(token),
            ch=used,
            m=message_id,
            d=delivery,
            why=why,
            exp=closes_on,
        )
        tokens[person["party_id"]] = token
        if delivery == "portal":
            portal_only += 1
        else:
            by_message += 1
    return Sent(len(aud.people), by_message, portal_only, tokens)


def close(conn, poll_id: uuid.UUID) -> None:
    """Closed now: no more answers. The answers stay."""
    row = poll(conn, poll_id)
    if row is None or row["status"] != "live":
        raise SurveyRefused("Only an open poll can be closed.")
    _q(
        conn,
        "UPDATE survey.survey SET status = 'retired', retired_at = clock_timestamp() WHERE id = :s",
        s=poll_id,
    )


# Reading -------------------------------------------------------------------------------------


def poll(conn, poll_id: uuid.UUID) -> dict | None:
    r = (
        _q(conn, "SELECT * FROM survey.survey WHERE id = :s AND kind = 'poll'", s=poll_id)
        .mappings()
        .one_or_none()
    )
    return dict(r) if r else None


def question_of(conn, poll_id: uuid.UUID) -> dict | None:
    r = (
        _q(
            conn,
            "SELECT * FROM survey.question WHERE survey_id = :s ORDER BY position LIMIT 1",
            s=poll_id,
        )
        .mappings()
        .one_or_none()
    )
    return dict(r) if r else None


def state(row: dict, today: date) -> str:
    if row["status"] == "draft":
        return "draft"
    if row["status"] == "retired" or (row["closes_on"] and row["closes_on"] < today):
        return "closed"
    return "open"


STATE_WORDS = {"draft": "Draft", "open": "Open", "closed": "Closed"}

POLLS_SQL = """
SELECT s.*, q.prompt, q.kind AS ask,
       (SELECT count(*) FROM survey.invitation i WHERE i.survey_id = s.id) AS asked,
       (SELECT count(*) FROM survey.response r WHERE r.survey_id = s.id) AS answered,
       (SELECT a.choice_label FROM (
            SELECT coalesce(a.choice, CASE WHEN a.yes THEN 'Yes' ELSE 'No' END) AS choice_label,
                   count(*) AS n
              FROM survey.answer a WHERE a.question_id = q.id GROUP BY 1
             ORDER BY 2 DESC, 1 LIMIT 1) a) AS leading
  FROM survey.survey s
  LEFT JOIN survey.question q ON q.survey_id = s.id AND q.position = 1
 WHERE s.property_id = ANY(:p) AND s.kind = 'poll'
 ORDER BY (s.status = 'draft') DESC, coalesce(s.published_at, s.created_at) DESC
 LIMIT :n
"""


def polls(s: Session, props: list, today: date, limit: int = 60) -> list[dict]:
    out = []
    for r in s.execute(text(POLLS_SQL), {"p": props, "n": limit}).mappings():
        row = dict(r)
        row["state"] = state(row, today)
        out.append(row)
    return out


def tally(s: Session, poll_id: uuid.UUID) -> dict | None:
    """The live count, for whoever may see it (the team, or a person who has answered when
    the team shows results); None for anyone else."""
    out = s.execute(text("SELECT survey.poll_tally_mine(:s)"), {"s": poll_id}).scalar()
    return _shares(out)


def tally_by_link(s: Session, token: str) -> dict | None:
    out = s.execute(text("SELECT survey.poll_tally_link(:h)"), {"h": token_hash(token)}).scalar()
    return _shares(out)


def _shares(out: dict | None) -> dict | None:
    if not out:
        return None
    total = sum(c["n"] for c in out["choices"])
    top = max((c["n"] for c in out["choices"]), default=0)
    for c in out["choices"]:
        c["pct"] = (100 * c["n"] / total) if total else 0
        c["leads"] = total > 0 and c["n"] == top
    out["total"] = total
    out["rate"] = (100 * out["answered"] / out["invited"]) if out["invited"] else None
    return out


def shown_to_respondents(t: dict | None) -> dict | None:
    """Respondents see the count once enough have answered that no one answer stands out."""
    return t if t and t["total"] >= MIN_SHOWN else None


def answers(s: Session, poll_id: uuid.UUID, limit: int = 200) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT r.id, r.submitted_at, r.via, r.agreement_id, "
                "concat_ws(' ', p.given_name, p.family_name) AS person, "
                "coalesce(a.choice, CASE WHEN a.yes THEN 'Yes' ELSE 'No' END) AS choice, "
                "(SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp "
                "  ON sp.id = x.space_id WHERE x.agreement_id = r.agreement_id "
                "  ORDER BY sp.code LIMIT 1) AS site "
                "FROM survey.response r JOIN identity.party p ON p.id = r.party_id "
                "LEFT JOIN survey.answer a ON a.response_id = r.id "
                "WHERE r.survey_id = :s ORDER BY r.submitted_at DESC LIMIT :n"
            ),
            {"s": poll_id, "n": limit},
        ).mappings()
    ]


def reach(s: Session, poll_id: uuid.UUID) -> dict:
    """How the poll reached people, and how they answered."""
    row = (
        s.execute(
            text(
                "SELECT count(*) AS asked, "
                "count(*) FILTER (WHERE i.delivery IN ('sent', 'delivered')) AS sent, "
                "count(*) FILTER (WHERE i.delivery = 'logged') AS logged, "
                "count(*) FILTER (WHERE i.delivery = 'portal') AS portal, "
                "count(*) FILTER (WHERE i.delivery IN ('failed', 'suppressed')) AS not_sent, "
                "count(r.id) FILTER (WHERE r.via = 'link') AS via_link, "
                "count(r.id) FILTER (WHERE r.via = 'portal') AS via_portal, "
                "count(r.id) FILTER (WHERE r.via = 'text') AS via_text "
                "FROM survey.invitation i LEFT JOIN survey.response r ON r.invitation_id = i.id "
                "WHERE i.survey_id = :s"
            ),
            {"s": poll_id},
        )
        .mappings()
        .one()
    )
    return dict(row)


def answer_by_text(s: Session, message_id: uuid.UUID) -> dict | None:
    """Record a reply of one number as the answer to the person's open poll, if it is one."""
    if message_id is None:
        return None
    return s.execute(text("SELECT survey.answer_by_text(:m)"), {"m": message_id}).scalar()


def mine(s: Session, party_id: uuid.UUID, today: date) -> list[dict]:
    """Polls waiting for this person (resident or team member)."""
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT i.id AS invitation_id, i.expires_on, s.id AS poll_id, q.* "
                "FROM survey.invitation i JOIN survey.survey s ON s.id = i.survey_id "
                "JOIN survey.question q ON q.survey_id = s.id AND q.position = 1 "
                "WHERE i.party_id = :p AND i.reason = 'poll' AND s.status = 'live' "
                "AND i.expires_on >= :t AND NOT EXISTS (SELECT 1 FROM survey.response r "
                "WHERE r.invitation_id = i.id) ORDER BY i.created_at DESC"
            ),
            {"p": party_id, "t": today},
        ).mappings()
    ]
