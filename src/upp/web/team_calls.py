"""Calls (decision 0052): every call recorded and transcribed, on the record of the resident,
vendor or prospect it was with. The log of every call, one call with its recording and
words, placing a call from any Call button, and the provider's voice webhooks."""

from __future__ import annotations

import uuid
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text

from upp.comms import calls as C
from upp.comms.providers import Sender, configured
from upp.comms.service import Refused
from upp.config import get_secret
from upp.service import voice
from upp.web.core import FLASHES, form_of, go, page, transaction
from upp.web.team import _base, properties, team_door
from upp.web.team_comms import _genuine_twilio

router = APIRouter()

FLASHES.update(
    {
        "call_placed": ("ok", "Call placed. It is recorded, and its words will appear here."),
        "call_simulated": (
            "ok",
            "Call written on the record. Telephony keys are not set yet, so nothing rang; "
            "add the recording below if the call was made another way.",
        ),
        "call_suppressed": (
            "guidance",
            "Not placed: there is no number on file, or they asked not to be called. The "
            "attempt is on the record.",
        ),
        "call_failed": ("guidance", "The provider could not place the call. The reason is below."),
        "call_unknown": ("guidance", "That call is not on the record."),
        "call_file_incomplete": ("guidance", "Choose whose record the call belongs on."),
        "call_filed": ("ok", "Call filed on the record."),
        "recording_saved": ("ok", "Recording saved. Its words appear as soon as they are heard."),
        "recording_refused": (
            "guidance",
            "Recordings can be WebM, Ogg, MP4, M4A, AAC, MP3 or WAV files, up to 200 MB.",
        ),
        "call_transcript_saved": ("ok", "Transcript saved with your name; earlier versions stay."),
        "call_transcript_empty": ("guidance", "Type what was said on the call."),
        "recording_stopped": (
            "ok",
            "Recording stopped. The request is on the record; what was said before it stays.",
        ),
    }
)

SHOWS = (
    ("all", "Every call"),
    ("resident", "Residents"),
    ("vendor", "Vendors"),
    ("prospect", "Prospects"),
    ("unfiled", "Not yet filed"),
)


def sender(request: Request) -> Sender:
    return getattr(request.app.state, "sender", None) or configured()


def _as(d) -> None:
    d.session.execute(text("SELECT set_config('upp.actor', :n, true)"), {"n": d.name})


def _call_or_404(d, call_id: uuid.UUID) -> dict:
    c = C.call(d.session, call_id)
    if c is None or c["property_id"] not in d.team_properties:
        raise HTTPException(404, "No such call.")
    return c


def _my_phone(d) -> str | None:
    return d.value(
        "SELECT value FROM identity.contact_point WHERE party_id = :p AND channel IN "
        "('voice', 'sms') AND retired_at IS NULL ORDER BY (channel = 'voice') DESC, "
        "created_at DESC LIMIT 1",
        p=d.party_id,
    )


def _tz(d) -> str | None:
    props = properties(d)
    return props[0]["time_zone"] if props else None


def _digits(raw: str | None) -> str:
    return "".join(ch for ch in (raw or "") if ch.isdigit())[-10:]


def _who_has(d, number: str) -> list[dict]:
    """Everyone at the team's properties who holds this number: residents on a lease (with
    the lease), vendors, and prospects."""
    if len(number) < 10:
        return []
    return d.rows(
        "SELECT DISTINCT ON (party_id, agreement_id) * FROM ("
        " SELECT cp.party_id, ap.agreement_id, 'resident' AS kind, "
        " concat_ws(' ', p.given_name, p.family_name) AS name, a.property_id, "
        " (a.status = 'active') AS current FROM identity.contact_point cp "
        " JOIN identity.party p ON p.id = cp.party_id "
        " JOIN agreement.agreement_party ap ON ap.party_id = cp.party_id "
        " JOIN agreement.agreement a ON a.id = ap.agreement_id "
        " WHERE cp.retired_at IS NULL AND cp.channel IN ('voice', 'sms') "
        " AND right(regexp_replace(cp.value, '\\D', '', 'g'), 10) = :n "
        " AND a.property_id = ANY(:props) AND a.status IN ('active', 'draft', 'ended') "
        " UNION ALL "
        " SELECT v.party_id, NULL, 'vendor', p.organization_name, v.home_property_id, true "
        " FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        " WHERE v.retired_at IS NULL AND right(regexp_replace(coalesce(v.phone, ''), '\\D', "
        " '', 'g'), 10) = :n "
        " UNION ALL "
        " SELECT cp.party_id, NULL, 'prospect', concat_ws(' ', p.given_name, p.family_name), "
        " r.entity_id, true FROM identity.contact_point cp "
        " JOIN identity.party p ON p.id = cp.party_id "
        " JOIN identity.party_role r ON r.party_id = cp.party_id AND r.role = 'prospect' "
        " WHERE cp.retired_at IS NULL AND cp.channel IN ('voice', 'sms') "
        " AND right(regexp_replace(cp.value, '\\D', '', 'g'), 10) = :n "
        " AND r.entity_id = ANY(:props)) x "
        "ORDER BY party_id, agreement_id, current DESC",
        n=number,
        props=d.team_properties,
    )


# The log ------------------------------------------------------------------------------------


@router.get("/team/calls")
def calls_page(request: Request, show: str = "all", q: str = ""):
    with team_door(request) as d:
        show = show if show in dict(SHOWS) else "all"
        rows = C.calls(d.session, kind=None if show == "all" else show, find=q or None)
        counts = C.counts(d.session)
        return page(
            request,
            "team/calls.html",
            d,
            **_base(d, "calls"),
            tz=_tz(d),
            rows=rows,
            counts=counts,
            shows=SHOWS,
            show=show,
            q=q,
            kinds=C.RECORD_KINDS,
            mins=C.seconds_words,
            live=type(sender(request)) is not Sender,
            recorded=sum(1 for r in rows if r["recording_id"]),
            heard=sum(1 for r in rows if r["words"]),
        )


# Placing a call -----------------------------------------------------------------------------


@router.get("/team/calls/dial")
def dial_page(request: Request, to: str = "", party: str = "", agreement: str = ""):
    """Every Call button lands here: who the number belongs to, the notice they will hear,
    and the team member's own phone to ring first."""
    with team_door(request) as d:
        number = _digits(to)
        who = _who_has(d, number)
        if party:
            who = [w for w in who if str(w["party_id"]) == party] or who
        if agreement:
            who = [w for w in who if str(w["agreement_id"]) == agreement] or who
        props = properties(d)
        prop = props[0] if props else None
        notice = d.value("SELECT comms.recording_notice(:p)", p=prop["id"]) if prop else None
        return page(
            request,
            "team/call_place.html",
            d,
            **_base(d, "calls"),
            tz=_tz(d),
            number=to.strip(),
            who=who,
            kinds=C.RECORD_KINDS,
            notice=notice,
            my_phone=_my_phone(d),
            live=type(sender(request)) is not Sender,
        )


@router.post("/team/calls/place")
async def place(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        _as(d)
        try:
            with d.session.begin_nested():
                choice = form.get("who", "")
                if choice == "new":
                    prop_id = props[0]["id"]
                    party_id = C.new_prospect(
                        d.session,
                        prop_id,
                        given=form.get("given", ""),
                        family=form.get("family", ""),
                        phone=form.get("number"),
                    )
                    agreement_id = None
                else:
                    party_s, _, agreement_s = choice.partition(":")
                    party_id = uuid.UUID(party_s)
                    agreement_id = uuid.UUID(agreement_s) if agreement_s else None
                    if agreement_id is not None:
                        prop_id = d.value(
                            "SELECT a.property_id FROM agreement.agreement a JOIN "
                            "agreement.agreement_party ap ON ap.agreement_id = a.id "
                            "WHERE a.id = :a AND ap.party_id = :p",
                            a=agreement_id,
                            p=party_id,
                        )
                    else:
                        prop_id = d.value(
                            "SELECT coalesce((SELECT home_property_id FROM service.vendor "
                            "WHERE party_id = :p), (SELECT entity_id FROM identity.party_role "
                            "WHERE party_id = :p AND role = 'prospect' ORDER BY created_at "
                            "DESC LIMIT 1))",
                            p=party_id,
                        )
                    if prop_id not in d.team_properties:
                        raise HTTPException(404, "That person is not at your properties.")
                placed = C.place_call(
                    d.session,
                    sender(request),
                    property_id=prop_id,
                    party_id=party_id,
                    agreement_id=agreement_id,
                    bridge_to=form.get("bridge_to"),
                )
        except ValueError as e:
            raise HTTPException(400, "Choose who to call.") from e
        except Refused as refused:
            return go("/team/calls", str(refused))
    key = {"sent": "call_placed", "logged": "call_simulated", "failed": "call_failed"}
    return go(f"/team/calls/{placed.id}", key.get(placed.status, "call_suppressed"))


# One call -----------------------------------------------------------------------------------


@router.get("/team/calls/{call_id}")
def call_page(request: Request, call_id: uuid.UUID):
    with team_door(request) as d:
        c = _call_or_404(d, call_id)
        recordings = d.rows(
            "SELECT id, seconds, source, recorded_at, recorded_by, media_type FROM "
            "comms.call_recording WHERE message_id = :m ORDER BY recorded_at",
            m=call_id,
        )
        number = c["from_value"] if c["direction"] == "in" else c["to_value"]
        return page(
            request,
            "team/call.html",
            d,
            **_base(d, "calls"),
            tz=_tz(d),
            c=c,
            recordings=recordings,
            versions=C.transcripts(d.session, call_id),
            stops=C.stops(d.session, call_id),
            who=_who_has(d, _digits(number)) if c["record_kind"] is None else [],
            kinds=C.RECORD_KINDS,
            mins=C.seconds_words,
            number=number,
            history=C.calls(d.session, party_id=c["party_id"], limit=12) if c["party_id"] else [],
        )


@router.get("/team/calls/{call_id}/audio/{recording_id}")
def audio(request: Request, call_id: uuid.UUID, recording_id: uuid.UUID):
    with team_door(request) as d:
        _call_or_404(d, call_id)
        r = d.row(
            "SELECT media_type, content FROM comms.call_recording WHERE id = :r "
            "AND message_id = :m",
            r=recording_id,
            m=call_id,
        )
        if r is None:
            raise HTTPException(404)
        return Response(
            bytes(r["content"]),
            media_type=r["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


@router.post("/team/calls/{call_id}/recording")
async def upload_recording(request: Request, call_id: uuid.UUID):
    back = f"/team/calls/{call_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _call_or_404(d, call_id)
        upload = form.get("recording")
        if upload is None or isinstance(upload, str) or not upload.filename:
            return go(back, "recording_refused")
        content = await upload.read()
        _as(d)
        try:
            with d.session.begin_nested():
                C.add_recording(
                    d.session,
                    call_id,
                    content=content,
                    media_type=upload.content_type or "",
                    seconds=voice.seconds_of(form.get("seconds")),
                )
        except voice.VoiceRefused:
            return go(back, "recording_refused")
    return go(back, "recording_saved")


@router.post("/team/calls/{call_id}/transcript")
async def typed(request: Request, call_id: uuid.UUID):
    back = f"/team/calls/{call_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        c = _call_or_404(d, call_id)
        if c["recording_id"] is None:
            return go(back, "recording_refused")
        _as(d)
        try:
            with d.session.begin_nested():
                C.type_transcript(d.session, c["recording_id"], form.get("words", ""), d.party_id)
        except voice.VoiceRefused:
            return go(back, "call_transcript_empty")
    return go(back + "#words", "call_transcript_saved")


@router.post("/team/calls/{call_id}/stop")
async def stop(request: Request, call_id: uuid.UUID):
    back = f"/team/calls/{call_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _call_or_404(d, call_id)
        _as(d)
        C.stop_recording(d.session, sender(request), call_id, form.get("why", ""))
    return go(back, "recording_stopped")


@router.post("/team/calls/{call_id}/file")
async def file(request: Request, call_id: uuid.UUID):
    back = f"/team/calls/{call_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        c = _call_or_404(d, call_id)
        _as(d)
        try:
            with d.session.begin_nested():
                choice = form.get("who", "")
                if choice == "new":
                    party_id = C.new_prospect(
                        d.session,
                        c["property_id"],
                        given=form.get("given", ""),
                        family=form.get("family", ""),
                        phone=c["from_value"] if c["direction"] == "in" else c["to_value"],
                    )
                    agreement_id, kind = None, "prospect"
                else:
                    kind, _, rest = choice.partition(":")
                    party_s, _, agreement_s = rest.partition(":")
                    party_id = uuid.UUID(party_s)
                    agreement_id = uuid.UUID(agreement_s) if agreement_s else None
                C.file_call(
                    d.session, call_id, party_id=party_id, agreement_id=agreement_id, kind=kind
                )
        except ValueError:
            return go(back, "call_file_incomplete")
        except Refused as refused:
            return go(back, str(refused))
    return go(back, "call_filed")


# Provider webhooks --------------------------------------------------------------------------


def _hook(path: str) -> str:
    return escape((get_secret("PUBLIC_URL") or "").rstrip("/") + path, {'"': "&quot;"})


def _twiml(body: str) -> Response:
    return Response(f"<Response>{body}</Response>", media_type="text/xml")


@router.post("/hooks/twilio/voice")
async def twilio_voice(request: Request):
    """A call to a community line: play the notice to everyone, then ring the office and
    record from the answer, or take a recorded message."""
    form = await _genuine_twilio(request)
    with transaction(request.app.state.engine, "upp_app") as s:
        mid = s.execute(
            text("SELECT comms.receive_call(:f, :t, 'twilio', :id)"),
            {"f": form.get("From", ""), "t": form.get("To", ""), "id": form.get("CallSid")},
        ).scalar()
        route = (
            s.execute(text("SELECT * FROM comms.call_route(:m)"), {"m": mid}).mappings().first()
            if mid
            else None
        )
    if route is None:
        return _twiml("<Say>This number is not in service.</Say><Hangup/>")
    rec = _hook("/hooks/twilio/recording")
    say = f"<Say>{escape(route['notice'])}</Say>"
    if route["bridge_to"]:
        return _twiml(
            say + f'<Dial record="record-from-answer-dual" recordingStatusCallback="{rec}" '
            f'recordingStatusCallbackEvent="completed">{escape(route["bridge_to"])}</Dial>'
        )
    return _twiml(
        say + "<Say>Please leave a message after the tone.</Say>"
        f'<Record maxLength="300" playBeep="true" recordingStatusCallback="{rec}"/>'
    )


@router.post("/hooks/twilio/notice")
async def twilio_notice(request: Request, p: uuid.UUID):
    """Played to the person we called, before they are connected."""
    await _genuine_twilio(request)
    with transaction(request.app.state.engine, "upp_app") as s:
        notice = s.execute(text("SELECT comms.recording_notice(:p)"), {"p": p}).scalar()
    return _twiml(f"<Say>{escape(notice or 'This call is recorded and transcribed.')}</Say>")


@router.post("/hooks/twilio/recording")
async def twilio_recording(request: Request):
    """A finished recording: fetch it from the provider, keep it, transcribe it."""
    form = await _genuine_twilio(request)
    if form.get("RecordingStatus", "completed") != "completed":
        return Response("", media_type="text/plain")
    content = sender(request).fetch_recording(form.get("RecordingUrl", ""))
    if not content:
        raise HTTPException(502, "The recording could not be fetched yet.")
    with transaction(request.app.state.engine, "upp_app") as s:
        rid = s.execute(
            text(
                "SELECT comms.attach_recording('twilio', :c, :r, 'audio/mpeg', :b, "
                "CAST(:sec AS numeric))"
            ),
            {
                "c": form.get("CallSid", ""),
                "r": form.get("RecordingSid", ""),
                "b": content,
                "sec": voice.seconds_of(form.get("RecordingDuration")),
            },
        ).scalar()
        if rid is not None:
            C.transcribe(s, rid, content, "audio/mpeg", hook=True)
    return Response("", media_type="text/plain")
