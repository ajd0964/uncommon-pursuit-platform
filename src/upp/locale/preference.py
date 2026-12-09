"""A person's chosen language (decision 0060).

The language is the person's own choice: set by them, or by a team member at their spoken
request, and recorded as such. It is never inferred and never taken from the Primary
Language sealed in the vault (decision 0053). It decides only the language of the person's
door and of what the platform sends them; no screening, pricing, leasing, marketing
audience or score reads it (tests/test_locale.py fails the build if one does)."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from upp.locale.catalog import SOURCE_LANGUAGE

SET_BY = ("self", "team_at_request")


def offered(conn) -> list[dict]:
    """The languages offered at every door, English first, then by English name."""
    rows = conn.execute(
        text(
            "SELECT tag, english_name, native_name, direction FROM locale.language "
            "WHERE offered ORDER BY tag <> 'en', english_name"
        )
    ).mappings()
    return [dict(r) for r in rows]


def chosen(conn, party_id: uuid.UUID) -> str | None:
    """The person's latest choice, or None if they have made none."""
    return conn.execute(
        text(
            "SELECT language FROM locale.preference WHERE party_id = :p "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1"
        ),
        {"p": party_id},
    ).scalar()


def choose(conn, party_id: uuid.UUID, language: str, set_by: str = "self") -> None:
    if set_by not in SET_BY:
        raise ValueError(f"set_by must be one of {SET_BY}")
    if chosen(conn, party_id) == language:
        return
    conn.execute(
        text("INSERT INTO locale.preference (party_id, language, set_by) VALUES (:p, :l, :s)"),
        {"p": party_id, "l": language, "s": set_by},
    )


def negotiate(accept_language: str | None, tags: list[str]) -> str:
    """The best offered language for a browser's Accept-Language header, else English."""
    if not accept_language:
        return SOURCE_LANGUAGE
    weighted = []
    for i, part in enumerate(accept_language.split(",")):
        bits = part.strip().split(";")
        tag = bits[0].strip()
        q = 1.0
        for b in bits[1:]:
            if b.strip().startswith("q="):
                try:
                    q = float(b.strip()[2:])
                except ValueError:
                    q = 0.0
        if tag:
            weighted.append((-q, i, tag))
    lowered = {t.lower(): t for t in tags}
    for _q, _i, tag in sorted(weighted):
        t = tag.lower()
        if t in lowered:
            return lowered[t]
        primary = t.split("-")[0]
        if primary in lowered:
            return lowered[primary]
    return SOURCE_LANGUAGE
