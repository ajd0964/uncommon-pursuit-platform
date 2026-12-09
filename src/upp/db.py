"""Database connection settings and per-transaction context."""

from __future__ import annotations

import os

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

DEFAULT_URL = "postgresql+psycopg://upp:upp@localhost:5432/upp"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


def make_engine(url: str | None = None) -> Engine:
    from upp.config import check_database_tls

    url = url or database_url()
    check_database_tls(url)
    return create_engine(url, future=True)


def set_context(
    bind: Session | Connection,
    *,
    actor: str | None = None,
    reason: str | None = None,
    session_token: str | None = None,
) -> None:
    """Set the acting user and the reason for a change for the current transaction only.

    Database triggers read these into the audit columns; they reset at commit or rollback.
    `session_token` is the token a successful sign-in returned: row-level security derives
    the person, and from their roles the properties they may see, from it alone, so a
    caller cannot widen its scope by claiming another identity.
    """
    if actor is not None:
        bind.execute(text("SELECT set_config('upp.actor', :v, true)"), {"v": actor})
    if reason is not None:
        bind.execute(text("SELECT set_config('upp.change_reason', :v, true)"), {"v": reason})
    if session_token is not None:
        bind.execute(text("SELECT set_config('upp.session', :v, true)"), {"v": session_token})
