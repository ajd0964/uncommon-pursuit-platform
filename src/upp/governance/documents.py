"""Documents filed under the entity's shortcode, their status under the retention schedule
(D17 §14), and legal holds (D24 §10; F13.04).

Records are never destroyed. A document is made inactive at the end of its retention
period with the Principal's approval, or erased only where law compels it or the content is
inappropriate-category information (D24 §08), and never while a legal hold covers it."""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from upp.db import set_context


class DocumentUnderHold(RuntimeError):
    """The document is covered by a legal hold and cannot be erased."""


def _one(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def file_document(
    session: Session,
    entity_id: uuid.UUID,
    *,
    title: str,
    media_type: str,
    content: bytes,
    retention_class: str,
    links: list[tuple[str, uuid.UUID]] = (),
    actor: str | None = None,
) -> uuid.UUID:
    """Record a document under the entity's live shortcode and link it to records.

    The bytes go to object storage at the returned row's storage_key
    (`<shortcode>/<retention class>/<document id>`); the deployment enabler wires the store.
    """
    set_context(session, actor=actor)
    shortcode = _one(
        session,
        "SELECT shortcode FROM entity.shortcode_assignment "
        "WHERE entity_id = :e AND retired_at IS NULL",
        e=entity_id,
    )
    doc_id = _one(session, "SELECT governance.uuid_v7()")
    _one(
        session,
        "INSERT INTO governance.document (id, entity_id, shortcode, title, media_type, "
        "byte_size, sha256, storage_key, retention_class) VALUES (:i, :e, :s, :t, :m, :n, :h, "
        ":k, :r) RETURNING id",
        i=doc_id,
        e=entity_id,
        s=shortcode,
        t=title,
        m=media_type,
        n=len(content),
        h=hashlib.sha256(content).digest(),
        k=f"{shortcode}/{retention_class}/{doc_id}",
        r=retention_class,
    )
    for table, record in links:
        session.execute(
            text(
                "INSERT INTO governance.document_link (document_id, table_name, record_id) "
                "VALUES (:d, :t, :r)"
            ),
            {"d": doc_id, "t": table, "r": record},
        )
    return doc_id


def change_document_status(
    session: Session,
    document_id: uuid.UUID,
    to_status: str,
    *,
    reason: str,
    approved_by: str,
    approval_ref: str | None = None,
    actor: str | None = None,
) -> None:
    """Make a document inactive or erased, logging the change with its approval first."""
    set_context(session, actor=actor, reason=reason)
    current = _one(
        session, "SELECT status FROM governance.document WHERE id = :d FOR UPDATE", d=document_id
    )
    try:
        with session.begin_nested():
            session.execute(
                text(
                    "INSERT INTO governance.record_status_change (table_name, record_id, "
                    "from_status, to_status, reason, approved_by, approval_ref) VALUES "
                    "('governance.document', :d, :f, :t, :r, :a, :ref)"
                ),
                {
                    "d": document_id,
                    "f": current,
                    "t": to_status,
                    "r": reason,
                    "a": approved_by,
                    "ref": approval_ref,
                },
            )
            session.execute(
                text("UPDATE governance.document SET status = :t WHERE id = :d"),
                {"t": to_status, "d": document_id},
            )
    except DBAPIError as exc:
        if "legal hold" in str(exc.orig):
            raise DocumentUnderHold(str(exc.orig).splitlines()[0]) from exc
        raise


def open_legal_hold(
    session: Session,
    matter: str,
    basis: str,
    *,
    opened_by: str,
    scope: list[tuple[str, uuid.UUID]],
) -> uuid.UUID:
    """Open a hold over entities, parties, documents or records. Opened on counsel's
    instruction through the system role; the doors cannot see holds."""
    set_context(session, actor=opened_by)
    hold = _one(
        session,
        "INSERT INTO governance.legal_hold (matter, basis, opened_by) VALUES (:m, :b, :o) "
        "RETURNING id",
        m=matter,
        b=basis,
        o=opened_by,
    )
    for kind, target in scope:
        session.execute(
            text(
                "INSERT INTO governance.legal_hold_scope (hold_id, kind, target) "
                "VALUES (:h, :k, :t)"
            ),
            {"h": hold, "k": kind, "t": target},
        )
    return hold


def release_legal_hold(session: Session, hold: uuid.UUID, *, released_by: str, reason: str):
    set_context(session, actor=released_by, reason=reason)
    session.execute(
        text(
            "UPDATE governance.legal_hold SET released_at = clock_timestamp(), "
            "released_by = :b, release_reason = :r WHERE id = :h AND released_at IS NULL"
        ),
        {"b": released_by, "r": reason, "h": hold},
    )
