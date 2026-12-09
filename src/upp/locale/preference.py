"""A person's primary and secondary language (decision 0062).

The languages are the person's own choice: set by them, or by a team member at their spoken
request, and recorded as such. It is never inferred and never taken from the Primary
Language sealed in the vault (decision 0053). Either may be a language the platform does not
offer yet; the door and messages use the first of the two that is offered, else English.
They decide only the language of the person's door and of what the platform sends them;
no screening, pricing, leasing, marketing audience or score reads them
(tests/test_locale.py fails the build if one does)."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from upp.locale.catalog import SOURCE_LANGUAGE

SET_BY = ("self", "team_at_request")
KEEP = object()  # choose(): carry the secondary language over unchanged


def offered(conn) -> list[dict]:
    """The languages offered at every door, English first, then by English name."""
    rows = conn.execute(
        text(
            "SELECT tag, english_name, native_name, direction FROM locale.language "
            "WHERE offered ORDER BY tag <> 'en', english_name"
        )
    ).mappings()
    return [dict(r) for r in rows]


def known(conn) -> list[dict]:
    """Every language the platform knows, offered or not, English first, then by name."""
    rows = conn.execute(
        text(
            "SELECT tag, english_name, native_name, direction, offered FROM locale.language "
            "ORDER BY tag <> 'en', english_name"
        )
    ).mappings()
    return [dict(r) for r in rows]


def languages(conn, party_id: uuid.UUID) -> tuple[str | None, str | None]:
    """The person's latest (primary, secondary), or (None, None) if they have chosen none."""
    row = conn.execute(
        text(
            "SELECT language, secondary FROM locale.preference WHERE party_id = :p "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1"
        ),
        {"p": party_id},
    ).one_or_none()
    return (row[0], row[1]) if row else (None, None)


def chosen(conn, party_id: uuid.UUID) -> str | None:
    """The language of the person's door: the first of their primary and secondary that is
    offered, or None when neither is (the door then stays in English)."""
    primary, secondary = languages(conn, party_id)
    if primary is None:
        return None
    tags = {r["tag"] for r in offered(conn)}
    return next((t for t in (primary, secondary) if t in tags), None)


def choose(
    conn,
    party_id: uuid.UUID,
    language: str,
    set_by: str = "self",
    secondary: object = KEEP,
) -> None:
    """Record a primary language, and a secondary one when given. Left out, the secondary
    carries over (cleared if it would repeat the primary); None clears it."""
    if set_by not in SET_BY:
        raise ValueError(f"set_by must be one of {SET_BY}")
    primary_was, secondary_was = languages(conn, party_id)
    if secondary is KEEP:
        secondary = secondary_was
    if secondary == language:
        secondary = None
    if (primary_was, secondary_was) == (language, secondary):
        return
    conn.execute(
        text(
            "INSERT INTO locale.preference (party_id, language, secondary, set_by) "
            "VALUES (:p, :l, :s2, :s)"
        ),
        {"p": party_id, "l": language, "s2": secondary, "s": set_by},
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
