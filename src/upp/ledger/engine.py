"""Engines and sessions for the ledger. The library addresses its tables unqualified, so
ledger connections resolve names in the ledger schema first."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from upp.config import SecretMissing, get_secret, is_production
from upp.db import database_url

# The accounting library's built-in salt. It is public (it ships in the library's
# config.toml), so it is refused wherever live data may be held.
PUBLIC_DEFAULT_SALT = "hashing salt"
MIN_SALT_LENGTH = 32


def configure_ledger_salt() -> None:
    """Set the library's ledger hashing salt from the secret store (`UPP_LEDGER_SALT`).

    The library seeds each posting's line hashes with this salt. The platform's own chain
    (ledger.chain, decision 0002) does not depend on it, but a public salt would let anyone
    who can write the tables recompute the library's hashes, so outside development and
    test a salt of at least 32 characters, other than the public default, is required."""
    from python_accounting.config import config

    salt = get_secret("LEDGER_SALT")
    if salt is None:
        if is_production():
            raise SecretMissing("UPP_LEDGER_SALT must be set outside development and test")
        salt = PUBLIC_DEFAULT_SALT
    elif (salt == PUBLIC_DEFAULT_SALT or len(salt) < MIN_SALT_LENGTH) and is_production():
        raise SecretMissing(
            f"UPP_LEDGER_SALT must be at least {MIN_SALT_LENGTH} characters and not the "
            "library's public default"
        )
    config.configure_hashing(salt=salt, algorithm=config.hashing.get("algorithm", "sha256"))


def ledger_engine(url: str | None = None, **kwargs) -> Engine:
    from upp.config import check_database_tls

    configure_ledger_salt()
    url = url or database_url()
    check_database_tls(url)
    connect_args = dict(kwargs.pop("connect_args", {}))
    connect_args["options"] = (connect_args.get("options", "") + " -c search_path=ledger").strip()
    return create_engine(url, connect_args=connect_args, **kwargs)


def ledger_session(engine: Engine):
    """An accounting session (python-accounting) bound directly to an engine.

    The library commits inside Ledger.post, so a session bound to an engine commits every
    posting the moment it is made. Platform code uses unit_of_work instead; this exists for
    tests and tools that want the library's own behaviour."""
    from python_accounting.database.session import get_session

    return get_session(engine)


@contextmanager
def unit_of_work(engine: Engine, *, sessions: int = 1) -> Iterator:
    """One database transaction that the platform owns, with accounting sessions bound to
    it. The library's internal commits become savepoints inside it, so everything done in
    the block (a charge, its posting, its context, the other half of an intercompany entry)
    commits together at the end of the block or not at all.

    Yields one session, or a tuple of `sessions` sessions sharing the transaction (one per
    entity, since a library session is scoped to one entity)."""
    from python_accounting.database.session import get_session

    connection = engine.connect()
    transaction = connection.begin()
    opened = [get_session(connection) for _ in range(sessions)]
    try:
        yield opened[0] if sessions == 1 else tuple(opened)
        for s in opened:
            s.flush()
        transaction.commit()
    except BaseException:
        transaction.rollback()
        raise
    finally:
        for s in opened:
            s.close()
        connection.close()
