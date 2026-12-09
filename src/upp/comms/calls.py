"""Every phone call recorded and transcribed, on the record of the person called (decision 0052).

A call through the platform rings the team member's phone, then the resident, vendor or
prospect, and records both sides from the answer. A call to a community's number is answered
by the platform, which plays the notice and rings the office. Every call, in every state,
hears the same notice before anyone speaks on the recording: the strictest state law asks
every party's consent, and one notice for everyone is also one standard for everyone (fair
housing: no caller is treated differently by who they are or where they call from).

The recording is kept as it was made; its words are transcribed on our own servers by the
same Whisper engine as voice notes (upp.service.voice), so no caller's voice leaves the
platform. A team member may type or correct the words; each version is kept.

A call made on a personal phone can still be noted by hand (upp.comms.service.log_call) and
its recording uploaded afterwards. Until a telephony provider is contracted the calls are
simulated: written on the record, nothing rings.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender, e164
from upp.comms.service import Refused, contact, may_reach
from upp.service import voice

RECORD_KINDS = {"resident": "Resident", "vendor": "Vendor", "prospect": "Prospect"}
MAX_RECORDING = 200_000_000
CALL_BODY = "Recorded call"


# Card and Social Security numbers said aloud are withheld from the words kept on the record
# (PCI DSS keeps card numbers out of anything that is not built to hold them). The audio
# stands as recorded; the team stops the recording before a card is read out.
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_SSN = re.compile(r"(?<!\d)\d{3}[- ]\d{2}[- ]\d{4}(?!\d)")


def withhold(words: str) -> str:
    words = _CARD.sub("[card number withheld]", words)
    return _SSN.sub("[number withheld]", words)


@dataclass
class Placed:
    id: uuid.UUID
    status: str
    reason: str | None


def number_for(s: Session, party_id: uuid.UUID) -> str | None:
    """The number to ring: a voice or mobile number on file, else a vendor's phone."""
    n = contact(s, party_id, "voice")
    if n:
        return n
    return s.execute(
        text(
            "SELECT phone FROM service.vendor WHERE party_id = :p AND retired_at IS NULL "
            "AND phone IS NOT NULL"
        ),
        {"p": party_id},
    ).scalar()


def jurisdiction_of(s: Session, property_id: uuid.UUID) -> str:
    return (
        s.execute(
            text("SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p"),
            {"p": property_id},
        ).scalar()
        or "US"
    )


def place_call(
    s: Session,
    sender: Sender,
    *,
    property_id: uuid.UUID,
    party_id: uuid.UUID,
    agreement_id: uuid.UUID | None,
    bridge_to: str | None,
) -> Placed:
    """Place a recorded call to a person and write it on their record."""
    to = number_for(s, party_id)
    bridge = e164(bridge_to) if bridge_to and any(ch.isdigit() for ch in bridge_to) else None
    juris = jurisdiction_of(s, property_id)
    notice = s.execute(text("SELECT comms.recording_notice(:p)"), {"p": property_id}).scalar_one()
    if to is None:
        status, reason, outcome = "suppressed", "No phone number on file", None
    elif not may_reach(s, party_id, "account", "voice"):
        status, reason, outcome = "suppressed", "Opted out of calls about the account", None
    else:
        outcome = sender.place_call(to, bridge, str(property_id))
        status, reason = outcome.status, outcome.reason
    mid = s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
            "direction, purpose, to_value, from_value, body, status, status_reason, provider, "
            "provider_id) VALUES (:prop, :p, :a, 'voice', 'out', 'account', :to, :fr, :b, :st, "
            ":why, :pv, :pid) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": party_id,
            "a": agreement_id,
            "to": to,
            "fr": outcome.from_value if outcome else None,
            "b": CALL_BODY,
            "st": status,
            "why": reason,
            "pv": outcome.provider if outcome else None,
            "pid": outcome.provider_id if outcome else None,
        },
    ).scalar_one()
    s.execute(
        text(
            "INSERT INTO comms.call (message_id, property_id, jurisdiction, all_party, notice, "
            "recorded, bridge_to) VALUES (:m, :p, :j, comms.all_party(:j), :n, :r, :b)"
        ),
        {
            "m": mid,
            "p": property_id,
            "j": juris,
            "n": notice,
            "r": status != "suppressed",
            "b": bridge,
        },
    )
    return Placed(mid, status, reason)


def add_recording(
    s: Session,
    message_id: uuid.UUID,
    *,
    content: bytes,
    media_type: str,
    seconds: float | None = None,
) -> uuid.UUID:
    """A recording uploaded by the team (a call made off the platform, or a provider file
    brought in by hand). It is transcribed as it is saved."""
    media_type = voice.media_type_of(media_type)
    if media_type not in voice.AUDIO_TYPES:
        raise voice.VoiceRefused("Recordings can be WebM, Ogg, MP4, M4A, AAC, MP3 or WAV files.")
    if not content or len(content) > MAX_RECORDING:
        raise voice.VoiceRefused("A recording can be up to 200 MB.")
    if seconds is not None and not 0 <= seconds <= 14400:
        seconds = None
    rid = s.execute(
        text(
            "INSERT INTO comms.call_recording (message_id, media_type, content, seconds, "
            "source) VALUES (:m, :t, :c, :sec, 'upload') RETURNING id"
        ),
        {"m": message_id, "t": media_type, "c": content, "sec": seconds},
    ).scalar_one()
    transcribe(s, rid, content, media_type)
    return rid


def transcribe(
    s: Session, recording_id: uuid.UUID, content: bytes, media_type: str, *, hook: bool = False
) -> bool:
    """Run the engine on a recording. A failure leaves it waiting for words; the recording
    always stands."""
    e = voice.engine()
    if e is None:
        return False
    try:
        heard = e.transcribe(content, media_type)
    except Exception:  # noqa: BLE001 - the recording stands even when the engine fails
        return False
    if heard is None or not heard.words.strip():
        return False
    words = withhold(heard.words.strip())[:200000]
    if hook:
        s.execute(
            text("SELECT comms.machine_transcript(:r, :w, :e, :l)"),
            {"r": recording_id, "w": words, "e": e.name, "l": heard.language},
        )
    else:
        s.execute(
            text(
                "INSERT INTO comms.call_transcript (recording_id, words, kind, engine, language) "
                "VALUES (:r, :w, 'machine', :e, :l)"
            ),
            {"r": recording_id, "w": words, "e": e.name, "l": heard.language},
        )
    return True


def type_transcript(
    s: Session, recording_id: uuid.UUID, words: str, by_party: uuid.UUID | None
) -> None:
    words = (words or "").strip()
    if not words:
        raise voice.VoiceRefused("Type what was said on the call.")
    if len(words) > 200000:
        raise voice.VoiceRefused("Keep a typed transcript to 200,000 characters.")
    s.execute(
        text(
            "INSERT INTO comms.call_transcript (recording_id, words, kind, by_party) "
            "VALUES (:r, :w, 'typed', :b)"
        ),
        {"r": recording_id, "w": words, "b": by_party},
    )


def stop_recording(s: Session, sender: Sender, message_id: uuid.UUID, why: str) -> bool:
    """The caller asked us not to record. The request is kept, the provider is told to stop,
    and what was recorded before it stays (the caller had heard the notice)."""
    why = (why or "").strip() or "The caller asked that the call not be recorded."
    row = s.execute(
        text("SELECT provider_id FROM comms.message WHERE id = :m AND channel = 'voice'"),
        {"m": message_id},
    ).first()
    if row is None:
        raise Refused("call_unknown")
    s.execute(
        text("INSERT INTO comms.call_stop (message_id, why) VALUES (:m, :w)"),
        {"m": message_id, "w": why[:400]},
    )
    return sender.stop_recording(row.provider_id)


def file_call(
    s: Session,
    message_id: uuid.UUID,
    *,
    party_id: uuid.UUID,
    agreement_id: uuid.UUID | None,
    kind: str,
) -> None:
    """File a call on a resident's, vendor's or prospect's record."""
    if kind not in RECORD_KINDS or (kind == "resident") != (agreement_id is not None):
        raise Refused("call_file_incomplete")
    s.execute(
        text(
            "INSERT INTO comms.call_filing (message_id, party_id, agreement_id, record_kind) "
            "VALUES (:m, :p, :a, :k)"
        ),
        {"m": message_id, "p": party_id, "a": agreement_id, "k": kind},
    )


def new_prospect(
    s: Session, property_id: uuid.UUID, *, given: str, family: str, phone: str | None
) -> uuid.UUID:
    """A caller who is not yet on any record, kept as a prospect at the community."""
    given, family = (given or "").strip(), (family or "").strip()
    if not (given or family):
        raise Refused("call_file_incomplete")
    pid = s.execute(
        text(
            "INSERT INTO identity.party (kind, given_name, family_name, registered_entity_id) "
            "VALUES ('person', nullif(:g, ''), nullif(:f, ''), :e) RETURNING id"
        ),
        {"g": given, "f": family, "e": property_id},
    ).scalar_one()
    s.execute(
        text(
            "INSERT INTO identity.party_role (party_id, role, entity_id, valid) VALUES "
            "(:p, 'prospect', :e, tstzrange(clock_timestamp(), NULL))"
        ),
        {"p": pid, "e": property_id},
    )
    if phone and sum(ch.isdigit() for ch in phone) >= 10:
        s.execute(
            text(
                "INSERT INTO identity.contact_point (party_id, channel, value) "
                "VALUES (:p, 'voice', :v)"
            ),
            {"p": pid, "v": phone.strip()},
        )
    return pid


_LOG = (
    "SELECT l.*, coalesce(nullif(concat_ws(' ', p.given_name, p.family_name), ''), "
    "p.organization_name) AS person, a.reference AS lease_reference, "
    "(SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp "
    " ON sp.id = x.space_id WHERE x.agreement_id = l.agreement_id ORDER BY sp.code LIMIT 1) "
    "AS site, v.id AS vendor_id, concat_ws(' ', tp.given_name, tp.family_name) AS typed_by "
    "FROM comms.call_log l LEFT JOIN identity.party p ON p.id = l.party_id "
    "LEFT JOIN agreement.agreement a ON a.id = l.agreement_id "
    "LEFT JOIN service.vendor v ON v.party_id = l.party_id "
    "LEFT JOIN identity.party tp ON tp.id = l.typed_by_party "
)


def calls(
    s: Session,
    *,
    kind: str | None = None,
    party_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    find: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """Calls the team member may see, newest first."""
    where, params = ["true"], {"n": limit}
    if kind == "unfiled":
        where.append("l.record_kind IS NULL")
    elif kind in RECORD_KINDS:
        where.append("l.record_kind = :k")
        params["k"] = kind
    if party_id is not None:
        where.append("l.party_id = :p")
        params["p"] = party_id
    if agreement_id is not None:
        where.append("l.agreement_id = :a")
        params["a"] = agreement_id
    if find:
        where.append(
            "(l.words ILIKE :f OR p.given_name ILIKE :f OR p.family_name ILIKE :f "
            "OR p.organization_name ILIKE :f OR l.from_value ILIKE :f OR l.to_value ILIKE :f)"
        )
        params["f"] = f"%{find.strip()}%"
    return [
        dict(r)
        for r in s.execute(
            text(
                _LOG
                + "WHERE "
                + " AND ".join(where)
                + " ORDER BY l.created_at DESC, l.id DESC LIMIT :n"
            ),
            params,
        ).mappings()
    ]


def call(s: Session, message_id: uuid.UUID) -> dict | None:
    r = s.execute(text(_LOG + "WHERE l.id = :m"), {"m": message_id}).mappings().first()
    return dict(r) if r else None


def transcripts(s: Session, message_id: uuid.UUID) -> list[dict]:
    """Every version of the words for a call's recordings, newest first."""
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT t.*, concat_ws(' ', p.given_name, p.family_name) AS typed_by "
                "FROM comms.call_transcript t JOIN comms.call_recording r "
                "ON r.id = t.recording_id LEFT JOIN identity.party p ON p.id = t.by_party "
                "WHERE r.message_id = :m ORDER BY t.created_at DESC, t.id DESC"
            ),
            {"m": message_id},
        ).mappings()
    ]


def stops(s: Session, message_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text("SELECT * FROM comms.call_stop WHERE message_id = :m ORDER BY stopped_at"),
            {"m": message_id},
        ).mappings()
    ]


def counts(s: Session) -> dict:
    """Calls by record kind, for the filter tabs."""
    out = {k: 0 for k in (*RECORD_KINDS, "unfiled", "all")}
    for k, n in s.execute(
        text("SELECT coalesce(record_kind, 'unfiled'), count(*) FROM comms.call_log GROUP BY 1")
    ):
        out[k] = n
        out["all"] += n
    return out


def seconds_words(seconds) -> str:
    if seconds is None:
        return "—"
    t = int(round(float(seconds)))
    return f"{t // 60}:{t % 60:02d}"
