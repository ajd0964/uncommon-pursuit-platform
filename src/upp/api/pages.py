"""Lists over the API (decision 0063): newest first, keyset continuation on the record's
time-ordered id, so a page never repeats or skips a record while others are written."""

from __future__ import annotations

import base64
import uuid

from pydantic import BaseModel, Field

from upp.api.door import invalid

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class Page[T](BaseModel):
    data: list[T]
    next_cursor: str | None = Field(None, description="Pass as `cursor` for the next page")


def after(cursor: str | None) -> uuid.UUID | None:
    if not cursor:
        return None
    try:
        return uuid.UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as e:
        raise invalid("That cursor is not one this API issued.") from e


def cursor_of(rows: list[dict], limit: int) -> tuple[list[dict], str | None]:
    """Trim the one extra row fetched to learn whether there is a next page."""
    if len(rows) <= limit:
        return rows, None
    rows = rows[:limit]
    last = rows[-1]["id"]
    return rows, base64.urlsafe_b64encode(last.bytes).decode().rstrip("=")
