"""Texts, calls and email from the console (decision 0032): one household at a time from its
record, many at once as a broadcast, each person's opt-outs, and the provider's webhooks for
replies and delivery receipts."""

from __future__ import annotations

import uuid
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import text

from upp.comms import email as email_client
from upp.comms.broadcast import audience, broadcasts, preview, send_broadcast, streets
from upp.comms.providers import Sender, configured, twilio_request_is_genuine
from upp.comms.service import (
    CHANNEL_WORDS,
    CHANNELS,
    PURPOSE_WORDS,
    PURPOSES,
    STATUS_WORDS,
    Refused,
    log_call,
    send,
    set_preference,
)
from upp.config import get_secret
from upp.fairhousing import service as fh
from upp.survey.poll import answer_by_text
from upp.web.core import FLASHES, form_of, go, page, transaction
from upp.web.team import _agreement_or_404, _base, properties, team_door

router = APIRouter()

FLASHES.update(
    {
        "text_choose": ("guidance", "Choose who the text is to."),
        "message_sent": ("ok", "Message sent. It is on the household's record."),
        "message_logged": (
            "ok",
            "Message recorded on the household's record. Messaging keys are not set yet, so it "
            "was not sent.",
        ),
        "message_suppressed": (
            "guidance",
            "Not sent: this person has opted out of that, or there is no number or address "
            "for it. The attempt is on the record.",
        ),
        "message_failed": (
            "guidance",
            "The provider could not send it. The reason is on the record.",
        ),
        "message_empty": ("guidance", "Please write the message."),
        "message_fair_housing": (
            "guidance",
            "Not sent. Its wording states a preference or limitation fair housing law "
            "forbids. The words and the reason are on the Fair Housing screen.",
        ),
        "message_subject": ("guidance", "An email needs a subject."),
        "message_too_long": ("guidance", "A text can be at most 1,600 characters."),
        "message_incomplete": ("guidance", "Please choose who, how and what it is about."),
        "call_logged": ("ok", "Call noted on the household's record."),
        "call_incomplete": ("guidance", "Please choose who and write what was said."),
        "preference_saved": ("ok", "Contact preference saved."),
        "preference_unknown": ("guidance", "That preference could not be saved."),
        "broadcast_sent": ("ok", "Broadcast recorded, with a copy on every household it went to."),
        "broadcast_nobody": ("guidance", "No household is in that audience."),
        "broadcast_audience": ("guidance", "Please choose who should hear it."),
    }
)


def sender(request: Request) -> Sender:
    """The app's sender if a test set one, else the one the server settings allow."""
    return getattr(request.app.state, "sender", None) or configured()


def _as(d) -> None:
    """Name the team member on what they send, so the record says who."""
    d.session.execute(text("SELECT set_config('upp.actor', :n, true)"), {"n": d.name})


def _lessee(d, agreement_id: uuid.UUID, party: str | None) -> uuid.UUID:
    try:
        pid = uuid.UUID(party or "")
    except ValueError as e:
        raise HTTPException(400, "Choose who.") from e
    ok = d.value(
        "SELECT 1 FROM agreement.agreement_party WHERE agreement_id = :a AND party_id = :p "
        "AND (upper_inf(valid) OR upper(valid) > current_date)",
        a=agreement_id,
        p=pid,
    )
    if not ok:
        raise HTTPException(400, "That person is not on this lease.")
    return pid


@router.post("/team/residents/{agreement_id}/message")
async def message(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        return _deliver(request, d, agreement_id, form, f"/team/residents/{agreement_id}")


def _deliver(request: Request, d, agreement_id: uuid.UUID, form: dict, back: str):
    """One message to one person on one lease, from the household's record or from Text."""
    a = _agreement_or_404(d, agreement_id)
    pid = _lessee(d, agreement_id, form.get("person"))
    purpose = form.get("purpose", "account")
    if purpose == "community":
        purpose = "account"  # one-to-one messages are about the account
    _as(d)
    try:  # read and logged first, so a held message stays on the Fair Housing record
        fh.guard(d.session.connection(), a["property_id"], "message", form.get("subject"),
                 form.get("body"))  # fmt: skip
    except fh.WordingHeld:
        return go(back + "#messages", "message_fair_housing")
    if form.get("channel") == "email" and email_client.mailbox(d.session, a["property_id"]):
        # Email from the household goes through the email client, so replies thread
        # back to it and it carries the central signature (decision 0055).
        try:
            with d.session.begin_nested():
                sent = email_client.send(
                    d.session,
                    sender(request),
                    property_id=a["property_id"],
                    by_party=d.party_id,
                    subject=form.get("subject", ""),
                    body=form.get("body", ""),
                    party_id=pid,
                    agreement_id=agreement_id,
                    kind="resident",
                    purpose=purpose if purpose in ("account", "legal") else "account",
                )
        except Refused as refused:
            key = {"email_empty": "message_empty", "email_subject": "message_subject"}
            return go(back + "#messages", key.get(str(refused), "message_incomplete"))
        done = {"sent": "message_sent", "logged": "message_logged", "failed": "message_failed"}
        return go(back, done.get(sent.status, "message_suppressed"))
    try:
        with d.session.begin_nested():
            r = send(
                d.session,
                sender(request),
                property_id=a["property_id"],
                agreement_id=agreement_id,
                party_id=pid,
                channel=form.get("channel", ""),
                purpose=purpose,
                body=form.get("body", ""),
                subject=form.get("subject"),
            )
    except Refused as refused:
        return go(back + "#messages", str(refused))
    key = {"sent": "message_sent", "logged": "message_logged", "failed": "message_failed"}
    return go(back, key.get(r.status, "message_suppressed"))


# Text (Ara 2026-12-10, decision 0078): every text in and out for the properties in view,
# and a new text to anyone on a current lease, from one screen. Sending goes through the same
# path as the household's record: opt-outs, STOP, Fair Housing wording and the provider.

TEXT_SHOWS = (("all", "Every text"), ("in", "Received"), ("out", "Sent"), ("problem", "Not sent"))


@router.get("/team/texts")
def texts_page(request: Request, show: str = "all", q: str = ""):
    with team_door(request) as d:
        b = _base(d, "texts")
        show = show if show in dict(TEXT_SHOWS) else "all"
        pids = [p["id"] for p in b["props"]]
        rows = [
            dict(r)
            for r in d.session.execute(
                text(
                    "SELECT m.id, m.created_at, m.direction, m.status, m.status_reason, m.body, "
                    "m.purpose, m.to_value, m.from_value, m.agreement_id, "
                    "coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) "
                    "AS person, (SELECT v.id FROM service.vendor v WHERE v.party_id = m.party_id) "
                    "AS vendor_id, (SELECT s.code FROM agreement.agreement_space x "
                    "JOIN inventory.space s ON s.id = x.space_id "
                    "WHERE x.agreement_id = m.agreement_id LIMIT 1) AS site "
                    "FROM comms.message m LEFT JOIN identity.party p ON p.id = m.party_id "
                    "WHERE m.channel = 'sms' AND m.property_id = ANY(:p) "
                    "AND (:show = 'all' OR (:show = 'in' AND m.direction = 'in') "
                    "OR (:show = 'out' AND m.direction = 'out' AND m.status IN "
                    "('logged', 'sent', 'delivered')) "
                    "OR (:show = 'problem' AND m.status IN ('failed', 'suppressed'))) "
                    "AND (:q = '' OR m.body ILIKE :like OR concat_ws(' ', p.given_name, "
                    "p.family_name) ILIKE :like OR m.to_value ILIKE :like "
                    "OR m.from_value ILIKE :like) "
                    "ORDER BY m.created_at DESC, m.id DESC LIMIT 300"
                ),
                {"p": pids, "show": show, "q": q.strip(), "like": f"%{q.strip()}%"},
            ).mappings()
        ]
        counts = dict(
            d.session.execute(
                text(
                    "SELECT count(*) AS all, count(*) FILTER (WHERE direction = 'in') AS in, "
                    "count(*) FILTER (WHERE direction = 'out' AND status IN "
                    "('logged', 'sent', 'delivered')) AS out, "
                    "count(*) FILTER (WHERE status IN ('failed', 'suppressed')) AS problem "
                    "FROM comms.message WHERE channel = 'sms' AND property_id = ANY(:p)"
                ),
                {"p": pids},
            )
            .mappings()
            .one()
        )
        people = [
            dict(r)
            for r in d.session.execute(
                text(
                    "SELECT a.id AS agreement_id, ap.party_id, "
                    "concat_ws(' ', p.given_name, p.family_name) AS person, s.code AS site, "
                    "(SELECT c.value FROM identity.contact_point c WHERE c.party_id = ap.party_id "
                    "AND c.channel = 'sms' AND c.retired_at IS NULL ORDER BY c.created_at DESC "
                    "LIMIT 1) AS mobile "
                    "FROM agreement.agreement a "
                    "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id "
                    "AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date) "
                    "JOIN identity.party p ON p.id = ap.party_id "
                    "LEFT JOIN agreement.agreement_space x ON x.agreement_id = a.id "
                    "LEFT JOIN inventory.space s ON s.id = x.space_id "
                    "WHERE a.property_id = ANY(:p) AND a.status NOT IN ('ended', 'cancelled') "
                    "ORDER BY s.code NULLS LAST, p.family_name, p.given_name"
                ),
                {"p": pids},
            ).mappings()
        ]
        vendors = [
            dict(r)
            for r in d.session.execute(
                text(
                    "SELECT v.id, p.organization_name AS name, v.phone IS NOT NULL AS mobile "
                    "FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
                    "WHERE v.retired_at IS NULL AND v.home_property_id = ANY(:p) ORDER BY 2"
                ),
                {"p": pids},
            ).mappings()
        ]
        return page(
            request,
            "team/texts.html",
            d,
            **b,
            rows=rows,
            counts=counts,
            shows=TEXT_SHOWS,
            show=show,
            q=q,
            people=people,
            vendors=vendors,
            purposes=[(k, v) for k, v in PURPOSES if k in ("account", "legal")],
            status_words=STATUS_WORDS,
            live=type(sender(request)) is not Sender,
            to=_preselect(request, people),
        )


def _digits(v: str | None) -> str:
    d = "".join(ch for ch in (v or "") if ch.isdigit())
    return d[-10:]


def _preselect(request: Request, people: list[dict]) -> str:
    """Who New Text starts addressed to: ?to=<lease>:<person> or v:<vendor> from a record,
    or ?phone=<number> from a Text button that knows only the number."""
    to = request.query_params.get("to", "")
    phone = _digits(request.query_params.get("phone"))
    if not to and phone:
        hit = next((p for p in people if p["mobile"] and _digits(p["mobile"]) == phone), None)
        if hit:
            to = f"{hit['agreement_id']}:{hit['party_id']}"
    return to


@router.post("/team/texts")
async def texts_send(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        agreement, _, person = (form.get("to") or "").partition(":")
        if agreement == "v":  # a vendor, by its register row
            return _text_vendor(request, d, person, form)
        try:
            agreement_id = uuid.UUID(agreement)
        except ValueError:
            return go("/team/texts#new", "text_choose")
        form = {**form, "person": person, "channel": "sms"}
        return _deliver(request, d, agreement_id, form, "/team/texts")


def _text_vendor(request: Request, d, vendor: str, form: dict):
    try:
        vid = uuid.UUID(vendor)
    except ValueError:
        return go("/team/texts#new", "text_choose")
    v = d.row(
        "SELECT v.party_id, v.home_property_id FROM service.vendor v WHERE v.id = :v "
        "AND v.retired_at IS NULL AND v.home_property_id = ANY(:p)",
        v=vid,
        p=d.team_properties,
    )
    if v is None:
        return go("/team/texts#new", "text_choose")
    _as(d)
    try:
        with d.session.begin_nested():
            r = send(
                d.session,
                sender(request),
                property_id=v["home_property_id"],
                agreement_id=None,
                party_id=v["party_id"],
                channel="sms",
                purpose="account",
                body=form.get("body", ""),
            )
    except Refused as refused:
        return go("/team/texts#new", str(refused))
    key = {"sent": "message_sent", "logged": "message_logged", "failed": "message_failed"}
    return go("/team/texts", key.get(r.status, "message_suppressed"))


@router.post("/team/residents/{agreement_id}/call")
async def call(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        pid = _lessee(d, agreement_id, form.get("person"))
        _as(d)
        try:
            with d.session.begin_nested():
                log_call(
                    d.session,
                    property_id=a["property_id"],
                    agreement_id=agreement_id,
                    party_id=pid,
                    direction=form.get("direction", ""),
                    notes=form.get("notes", ""),
                )
        except Refused as refused:
            return go(back, str(refused))
    return go(back, "call_logged")


@router.post("/team/residents/{agreement_id}/preference")
async def preference(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}#people"
    with team_door(request) as d:
        form = await form_of(request, d)
        _agreement_or_404(d, agreement_id)
        pid = _lessee(d, agreement_id, form.get("person"))
        allowed = form.get("allowed") == "yes"
        _as(d)
        try:
            with d.session.begin_nested():
                set_preference(
                    d.session,
                    pid,
                    form.get("purpose", ""),
                    form.get("channel", ""),
                    allowed,
                    f"Asked the office; recorded by {d.name}",
                )
        except Refused as refused:
            return go(back, str(refused))
    return go(back, "preference_saved")


# Broadcasts --------------------------------------------------------------------------------


@router.get("/team/broadcasts")
def broadcasts_page(
    request: Request,
    channel: str = "sms",
    purpose: str = "community",
    to: str = "all",
    sites: str = "",
):
    with team_door(request) as d:
        props = properties(d)
        prop = props[0] if props else None
        channel = channel if channel in CHANNEL_WORDS else "sms"
        purpose = purpose if purpose in PURPOSE_WORDS else "community"
        aud = counts = None
        problem = None
        if prop:
            try:
                aud = audience(d.session, prop["id"], to, sites)
                counts = preview(d.session, aud, channel, purpose)
            except Refused as refused:
                problem = str(refused)
        return page(
            request,
            "team/broadcasts.html",
            d,
            **_base(d, "broadcasts"),
            channels=CHANNELS,
            purposes=[x for x in PURPOSES if x[0] != "survey"],
            channel=channel,
            purpose=purpose,
            to=to,
            sites=sites,
            streets=streets(d.session, prop["id"]) if prop else [],
            aud=aud,
            counts=counts,
            problem=problem,
            history=broadcasts(d.session, d.team_properties),
            channel_words=CHANNEL_WORDS,
            purpose_words=PURPOSE_WORDS,
            live=type(sender(request)) is not Sender,
        )


@router.post("/team/broadcasts")
async def broadcast_send(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]
        _as(d)
        try:
            fh.guard(d.session.connection(), prop["id"], "broadcast", form.get("subject"),
                     form.get("body"))  # fmt: skip
        except fh.WordingHeld:
            return go("/team/broadcasts", "message_fair_housing")
        try:
            with d.session.begin_nested():
                aud = audience(d.session, prop["id"], form.get("to", ""), form.get("sites", ""))
                bid = send_broadcast(
                    d.session,
                    sender(request),
                    property_id=prop["id"],
                    aud=aud,
                    channel=form.get("channel", ""),
                    purpose=form.get("purpose", ""),
                    body=form.get("body", ""),
                    subject=form.get("subject"),
                )
        except Refused as refused:
            return go("/team/broadcasts", str(refused))
        from upp.notify import events

        events.broadcast_sent(
            d.session, prop["id"], bid, aud.people, form.get("subject"), form.get("body", "")
        )
    return go(f"/team/broadcasts/{bid}", "broadcast_sent")


@router.get("/team/broadcasts/{broadcast_id}")
def broadcast_detail(request: Request, broadcast_id: uuid.UUID):
    with team_door(request) as d:
        b = d.row("SELECT * FROM comms.broadcast WHERE id = :b", b=broadcast_id)
        if b is None:
            raise HTTPException(404, "No such broadcast.")
        rows = d.rows(
            "SELECT m.*, concat_ws(' ', p.given_name, p.family_name) AS person, "
            "(SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp "
            "ON sp.id = x.space_id WHERE x.agreement_id = m.agreement_id ORDER BY sp.code "
            "LIMIT 1) AS site FROM comms.message m LEFT JOIN identity.party p "
            "ON p.id = m.party_id WHERE m.broadcast_id = :b ORDER BY site, m.id",
            b=broadcast_id,
        )
        return page(
            request,
            "team/broadcast.html",
            d,
            **_base(d, "broadcasts"),
            b=b,
            rows=rows,
            channel_words=CHANNEL_WORDS,
            purpose_words=PURPOSE_WORDS,
            status_words=STATUS_WORDS,
        )


# Provider webhooks -------------------------------------------------------------------------


def _public_url(request: Request) -> str:
    base = get_secret("PUBLIC_URL")
    # Twilio signs the whole URL it called, query string included (the call notice carries
    # ?p=...), so the URL checked must keep it.
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return (base.rstrip("/") + path) if base else str(request.url)


async def _genuine_twilio(request: Request) -> dict:
    form = dict((await request.form()).items())
    if not twilio_request_is_genuine(
        _public_url(request), form, request.headers.get("X-Twilio-Signature")
    ):
        raise HTTPException(403, "Not signed by the messaging provider.")
    return form


@router.post("/hooks/twilio/sms")
async def twilio_sms(request: Request):
    form = await _genuine_twilio(request)
    with transaction(request.app.state.engine, "upp_app") as s:
        message_id = s.execute(
            text("SELECT comms.receive_sms(:f, :t, :b, 'twilio', :id)"),
            {
                "f": form.get("From", ""),
                "t": form.get("To", ""),
                "b": form.get("Body", ""),
                "id": form.get("MessageSid"),
            },
        ).scalar()
        # A reply of one number answers the person's open poll (decision 0045).
        answered = answer_by_text(s, message_id)
    if answered:
        thanks = escape(f"Thank you. Your answer, {answered['choice']}, is counted.")
        return Response(f"<Response><Message>{thanks}</Message></Response>", media_type="text/xml")
    # An empty TwiML answer: replies to STOP and START are sent by the carrier and Twilio.
    return Response("<Response/>", media_type="text/xml")


TWILIO_STATUS = {
    "queued": None,
    "accepted": None,
    "sending": None,
    "sent": "sent",
    "delivered": "delivered",
    "undelivered": "failed",
    "failed": "failed",
    "completed": "delivered",
    "busy": "failed",
    "no-answer": "failed",
    "canceled": "failed",
}


@router.post("/hooks/twilio/status")
async def twilio_status(request: Request):
    form = await _genuine_twilio(request)
    sid = form.get("MessageSid") or form.get("CallSid")
    raw = form.get("MessageStatus") or form.get("CallStatus") or ""
    status = TWILIO_STATUS.get(raw)
    if sid and status:
        why = form.get("ErrorCode")
        with transaction(request.app.state.engine, "upp_app") as s:
            s.execute(
                text("SELECT comms.delivery_status('twilio', :id, :st, :why)"),
                {
                    "id": sid,
                    "st": status,
                    "why": f"Twilio {raw}" + (f" (error {why})" if why else "")
                    if status == "failed"
                    else None,
                },
            )
    return PlainTextResponse("")
