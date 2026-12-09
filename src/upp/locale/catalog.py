"""The catalog of translated strings (decision 0060).

Every string the doors show is written in English and translated by its English source
text, as gettext does. A translation reaches a reader only once a person other than its
drafter has approved it (D16 Rule 5: no system-generated language). Until then the English
shows, and the miss is counted so the gap is visible on the Translations screen.

Approved strings load once per language into memory and refresh when the catalog
changes, so a page costs no query per string at any portfolio size."""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

SOURCE_LANGUAGE = "en"
REFRESH_SECONDS = 30

# The language of the page being drawn. Set per request by the doors.
current: ContextVar[str] = ContextVar("upp_language", default=SOURCE_LANGUAGE)

_lock = threading.Lock()
_engine: Engine | None = None
_strings: dict[str, dict[tuple[str, str], str]] = {}
_stamp: object = None
_checked = 0.0
misses: Counter = Counter()  # (language, msgid) -> times shown in English for want of one


def bind(engine: Engine) -> None:
    """Point the catalog at the database the doors use."""
    global _engine, _stamp, _checked
    with _lock:
        _engine = engine
        _strings.clear()
        _stamp = None
        _checked = 0.0


def refresh(force: bool = False) -> None:
    """Reload approved strings when the catalog has changed since the last load."""
    global _stamp, _checked
    if _engine is None:
        return
    now = time.monotonic()
    if not force and now - _checked < REFRESH_SECONDS:
        return
    with _lock:
        _checked = now
        with _engine.connect() as c:
            stamp = c.execute(
                text(
                    "SELECT count(*), max(greatest(recorded_at, approved_at)) "
                    "FROM locale.message WHERE status = 'approved'"
                )
            ).one()
            if tuple(stamp) == _stamp and not force:
                return
            rows = c.execute(
                text(
                    "SELECT language, context, msgid, msgstr FROM locale.message "
                    "WHERE status = 'approved'"
                )
            ).all()
        fresh: dict[str, dict[tuple[str, str], str]] = {}
        for lang, ctx, msgid, msgstr in rows:
            fresh.setdefault(lang, {})[(ctx, msgid)] = msgstr
        _strings.clear()
        _strings.update(fresh)
        _stamp = tuple(stamp)


def _chain(lang: str) -> list[str]:
    """es-US, then es. English is the source and needs no lookup."""
    parts = lang.split("-")
    return ["-".join(parts[:i]) for i in range(len(parts), 0, -1)]


def lookup(msgid: str, context: str = "", lang: str | None = None) -> str:
    lang = lang or current.get()
    if lang == SOURCE_LANGUAGE or lang.startswith(SOURCE_LANGUAGE + "-"):
        return msgid
    refresh()
    for tag in _chain(lang):
        hit = _strings.get(tag, {}).get((context, msgid))
        if hit is not None:
            return hit
    misses[(lang, msgid)] += 1
    return msgid


def gettext(msgid: str) -> str:
    return lookup(msgid)


def ngettext(singular: str, plural: str, n: int) -> str:
    # Plural forms are carried as two entries keyed by their English forms.
    return lookup(singular if n == 1 else plural)


def pgettext(context: str, msgid: str) -> str:
    return lookup(msgid, context)


def npgettext(context: str, singular: str, plural: str, n: int) -> str:
    return lookup(singular if n == 1 else plural, context)


# Drafts, approval and coverage ------------------------------------------------------------


def add_draft(
    conn,
    language: str,
    msgid: str,
    msgstr: str,
    *,
    source: str,
    context: str = "",
    canon_text: bool = False,
) -> bool:
    """Record a draft translation unless the same words are already recorded. Returns
    whether a row was added."""
    exists = conn.execute(
        text(
            "SELECT 1 FROM locale.message WHERE language = :l AND context = :c AND msgid = :m "
            "AND msgstr = :s AND status <> 'retired'"
        ),
        {"l": language, "c": context, "m": msgid, "s": msgstr},
    ).first()
    if exists:
        return False
    conn.execute(
        text(
            "INSERT INTO locale.message (language, msgid, context, msgstr, source, canon_text) "
            "VALUES (:l, :m, :c, :s, :src, :canon)"
        ),
        {"l": language, "m": msgid, "c": context, "s": msgstr, "src": source, "canon": canon_text},
    )
    return True


def approve(conn, message_id) -> None:
    """Approve a draft. The database refuses an approval by its drafter or one using a
    prohibited glossary word; an earlier approved translation of the same string retires."""
    row = conn.execute(
        text(
            "SELECT language, context, msgid FROM locale.message WHERE id = :i AND status = 'draft'"
        ),
        {"i": message_id},
    ).one()
    conn.execute(
        text(
            "UPDATE locale.message SET status = 'retired' WHERE language = :l AND context = :c "
            "AND msgid = :m AND status = 'approved'"
        ),
        {"l": row.language, "c": row.context, "m": row.msgid},
    )
    conn.execute(
        text("UPDATE locale.message SET status = 'approved' WHERE id = :i"), {"i": message_id}
    )


def retire(conn, message_id) -> None:
    conn.execute(
        text("UPDATE locale.message SET status = 'retired' WHERE id = :i AND status <> 'retired'"),
        {"i": message_id},
    )


def load_po(conn, path: Path | str, language: str, *, source: str) -> int:
    """Import a .po file (the translators' exchange format). Every string arrives as a
    draft, whoever wrote it. Returns the number of drafts added."""
    from babel.messages.pofile import read_po

    with open(path, "rb") as fh:
        cat = read_po(fh, locale=language.replace("-", "_"))
    added = 0
    for m in cat:
        if not m.id or not m.string:
            continue
        ids = m.id if isinstance(m.id, tuple) else (m.id,)
        strs = m.string if isinstance(m.string, tuple) else (m.string,)
        for msgid, msgstr in zip(ids, strs, strict=False):
            if msgstr:
                canon = "canon" in (m.auto_comments or []) or any(
                    "canon" in c for c in (m.auto_comments or [])
                )
                added += add_draft(
                    conn,
                    language,
                    msgid,
                    msgstr,
                    source=source,
                    context=m.context or "",
                    canon_text=canon,
                )
    return added


def export_po(conn, language: str, msgids: Iterable[str]) -> bytes:
    """A .po file of every source string for a translator, with the approved translation
    where there is one."""
    from io import BytesIO

    from babel.messages.catalog import Catalog
    from babel.messages.pofile import write_po

    approved = dict(
        conn.execute(
            text(
                "SELECT msgid, msgstr FROM locale.message WHERE language = :l "
                "AND status = 'approved' AND context = ''"
            ),
            {"l": language},
        ).all()
    )
    cat = Catalog(locale=language.replace("-", "_"), project="The Uncommon Pursuit Platform")
    for msgid in sorted(set(msgids)):
        cat.add(msgid, approved.get(msgid, ""))
    out = BytesIO()
    write_po(out, cat, width=0)
    return out.getvalue()


TEMPLATES = Path(__file__).resolve().parent.parent / "web" / "templates"


def extract(paths: Iterable[Path]) -> set[str]:
    """Every string marked for translation in the given templates."""
    from jinja2.ext import babel_extract

    found: set[str] = set()
    for path in paths:
        with open(path, "rb") as fh:
            for _line, _func, message, _comments in babel_extract(
                fh, ("_", "gettext", "ngettext", "pgettext"), [], {"extensions": "jinja2.ext.i18n"}
            ):
                for m in message if isinstance(message, tuple) else (message,):
                    if m:
                        found.add(m)
    return found


def door_strings(door: str = "resident") -> set[str]:
    """Every marked string of a door: its templates and the shared frame."""
    paths = list((TEMPLATES / door).glob("*.html")) + [
        TEMPLATES / "base.html",
        TEMPLATES / "_flash.html",
        TEMPLATES / "_eho.html",
    ]
    if door == "resident":
        paths.append(TEMPLATES / "sign_in.html")
    found = extract(paths)
    if door == "resident":
        from upp.web.core import PYTHON_STRINGS

        found |= set(PYTHON_STRINGS)
    return found


def coverage(conn, language: str, msgids: Iterable[str]) -> dict:
    """How many of the given strings have an approved translation, and which do not."""
    msgids = set(msgids)
    have = {
        r[0]
        for r in conn.execute(
            text(
                "SELECT msgid FROM locale.message WHERE language = :l AND status = 'approved' "
                "AND msgid = ANY(:ids)"
            ),
            {"l": language, "ids": list(msgids)},
        )
    }
    missing = sorted(msgids - have)
    return {
        "total": len(msgids),
        "approved": len(have),
        "missing": missing,
        "share": (len(have) / len(msgids)) if msgids else 1.0,
    }
