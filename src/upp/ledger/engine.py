"""Engines and sessions for the ledger. The library addresses its tables unqualified, so
ledger connections resolve names in the ledger schema first."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from upp.db import database_url


def ledger_engine(url: str | None = None, **kwargs) -> Engine:
    connect_args = dict(kwargs.pop("connect_args", {}))
    connect_args["options"] = (connect_args.get("options", "") + " -c search_path=ledger").strip()
    return create_engine(url or database_url(), connect_args=connect_args, **kwargs)


def ledger_session(engine: Engine):
    """An accounting session (python-accounting) bound to a ledger engine."""
    from python_accounting.database.session import get_session

    return get_session(engine)
