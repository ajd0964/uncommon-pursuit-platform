"""Voice notes on a request, and their transcripts (decision 0049).

A resident, a team member or a technician on the field phone records what they mean in their
own voice. The recording is kept as it was made, and its words are transcribed beside it, so
the request carries both what was said and what was understood.

Transcription runs on our own servers with an open-source Whisper model (ruling held for the
owner's veto): no resident's voice leaves the platform. Where the engine is not installed
(UPP_WHISPER_MODEL unset, as in development and tests), a note waits for its transcript and a
team member may type one; a typed transcript says who typed it. Until the job runner (E06)
exists, the engine runs when the note is saved.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

AUDIO_TYPES = {
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/mpeg",
    "audio/wav",
    "audio/x-m4a",
    "audio/aac",
}
# What browsers and phones send, mapped onto the kinds the record keeps.
ALIASES = {
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/m4a": "audio/x-m4a",
    "audio/mp3": "audio/mpeg",
    "video/webm": "audio/webm",  # some browsers label an audio-only recording this way
    "video/mp4": "audio/mp4",
}
MAX_VOICE = 25_000_000
MOST_SECONDS = 600  # ten minutes a note
MOST_RESIDENT_NOTES = 3


class VoiceRefused(ValueError):
    """A note the record cannot hold, in words the person can act on."""


@dataclass(frozen=True)
class Heard:
    words: str
    language: str | None


class Engine(Protocol):
    name: str

    def transcribe(self, content: bytes, media_type: str) -> Heard | None: ...


class WhisperLocal:
    """faster-whisper on our own server, with the model at UPP_WHISPER_MODEL."""

    name = "whisper-local"

    def __init__(self, model_path: str):
        from faster_whisper import WhisperModel  # imported only where installed

        self._model = WhisperModel(model_path, device="cpu", compute_type="int8")

    def transcribe(self, content: bytes, media_type: str) -> Heard | None:
        suffix = "." + media_type.split("/")[-1].replace("x-", "").replace("mpeg", "mp3")
        with tempfile.NamedTemporaryFile(suffix=suffix) as f:
            f.write(content)
            f.flush()
            segments, info = self._model.transcribe(f.name, vad_filter=True)
            words = " ".join(seg.text.strip() for seg in segments).strip()
        return Heard(words, info.language) if words else None


_engine: Engine | None = None
_engine_loaded = False


def engine() -> Engine | None:
    """The transcription engine, or None where none is installed."""
    global _engine, _engine_loaded
    if not _engine_loaded:
        _engine_loaded = True
        path = os.environ.get("UPP_WHISPER_MODEL")
        if path:
            try:
                _engine = WhisperLocal(path)
            except Exception:  # noqa: BLE001 - a missing engine leaves notes waiting
                _engine = None
    return _engine


def use_engine(e: Engine | None) -> None:
    """Set the engine (tests and the demonstration)."""
    global _engine, _engine_loaded
    _engine, _engine_loaded = e, True


def media_type_of(raw: str | None) -> str:
    t = (raw or "").split(";")[0].strip().lower()
    return ALIASES.get(t, t)


def add_voice(
    s: Session,
    issue_id: uuid.UUID,
    *,
    content: bytes,
    media_type: str,
    by_party: uuid.UUID,
    seconds: float | None = None,
    resident: bool = False,
) -> uuid.UUID:
    media_type = media_type_of(media_type)
    if media_type not in AUDIO_TYPES:
        raise VoiceRefused("Voice notes can be WebM, Ogg, MP4, M4A, AAC, MP3 or WAV recordings.")
    if not content or len(content) > MAX_VOICE:
        raise VoiceRefused("A voice note can be up to 25 MB.")
    if seconds is not None and not 0 <= seconds <= MOST_SECONDS:
        seconds = None
    if resident:
        have = s.execute(
            text("SELECT count(*) FROM service.issue_voice WHERE issue_id = :i AND by_party = :b"),
            {"i": issue_id, "b": by_party},
        ).scalar_one()
        if have >= MOST_RESIDENT_NOTES:
            raise VoiceRefused(f"A request holds up to {MOST_RESIDENT_NOTES} of your voice notes.")
    vid = s.execute(
        text(
            "INSERT INTO service.issue_voice (issue_id, media_type, content, seconds, by_party) "
            "VALUES (:i, :m, :c, :sec, :b) RETURNING id"
        ),
        {"i": issue_id, "m": media_type, "c": content, "sec": seconds, "b": by_party},
    ).scalar_one()
    transcribe(s, vid, content, media_type)
    return vid


def transcribe(s: Session, voice_id: uuid.UUID, content: bytes, media_type: str) -> bool:
    """Run the engine on a note. A failure leaves the note waiting; it never loses it."""
    e = engine()
    if e is None:
        return False
    try:
        heard = e.transcribe(content, media_type)
    except Exception:  # noqa: BLE001 - the recording stands even when the engine fails
        return False
    if heard is None or not heard.words.strip():
        return False
    s.execute(
        text(
            "INSERT INTO service.voice_transcript (voice_id, words, kind, engine, language) "
            "VALUES (:v, :w, 'machine', :e, :l)"
        ),
        {"v": voice_id, "w": heard.words.strip()[:20000], "e": e.name, "l": heard.language},
    )
    return True


def type_transcript(s: Session, voice_id: uuid.UUID, words: str, by_party: uuid.UUID) -> None:
    words = (words or "").strip()
    if not words:
        raise VoiceRefused("Type what the note says.")
    if len(words) > 20000:
        raise VoiceRefused("Keep a typed transcript to 20,000 characters.")
    s.execute(
        text(
            "INSERT INTO service.voice_transcript (voice_id, words, kind, by_party) "
            "VALUES (:v, :w, 'typed', :b)"
        ),
        {"v": voice_id, "w": words, "b": by_party},
    )


def notes(s: Session, issue_id: uuid.UUID) -> list[dict]:
    """Every voice note on a request, oldest first, each with its latest transcript."""
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT v.id, v.seconds, v.recorded_at, v.by_party, "
                "(v.by_party IS NOT DISTINCT FROM i.party_id AND i.party_id IS NOT NULL) "
                "AS theirs, concat_ws(' ', p.given_name, p.family_name) AS who, "
                "t.words, t.kind, t.engine, t.created_at AS heard_at, "
                "concat_ws(' ', tp.given_name, tp.family_name) AS typed_by "
                "FROM service.issue_voice v JOIN service.service_issue i ON i.id = v.issue_id "
                "LEFT JOIN identity.party p ON p.id = v.by_party "
                "LEFT JOIN LATERAL (SELECT * FROM service.voice_transcript x "
                "  WHERE x.voice_id = v.id ORDER BY x.created_at DESC, x.id DESC LIMIT 1) t "
                "  ON true "
                "LEFT JOIN identity.party tp ON tp.id = t.by_party "
                "WHERE v.issue_id = :i ORDER BY v.recorded_at, v.id"
            ),
            {"i": issue_id},
        ).mappings()
    ]


def seconds_of(raw: str | None) -> float | None:
    try:
        return round(float(raw), 1) if raw else None
    except ValueError:
        return None
