"""Entity register operations. The database enforces every rule; this layer validates
early, gives clear errors and sets the audit context."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql.ranges import Range
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.entity.models import Entity, EntityKind, Ownership, ShortcodeAssignment

SHORTCODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9]{0,3}$")


class InvalidShortcode(ValueError):
    pass


class ShortcodeUnavailable(ValueError):
    pass


def normalise_shortcode(raw: str) -> str:
    """Upper-case and trim a user-typed code, and check its form."""
    code = raw.strip().upper()
    if not SHORTCODE_PATTERN.fullmatch(code):
        raise InvalidShortcode(
            f"{raw!r} is not a valid shortcode: use 1 to 4 letters and digits, "
            "beginning with a letter"
        )
    return code


def _ensure_never_assigned(session: Session, code: str) -> None:
    prior = session.get(ShortcodeAssignment, code)
    if prior is not None:
        raise ShortcodeUnavailable(
            f"shortcode {code} was assigned on {prior.assigned_at:%Y-%m-%d} and can never be reused"
        )


def create_entity(
    session: Session,
    *,
    shortcode: str,
    legal_name: str,
    kind: EntityKind,
    display_name: str | None = None,
    formed_on: date | None = None,
    actor: str | None = None,
) -> Entity:
    code = normalise_shortcode(shortcode)
    _ensure_never_assigned(session, code)
    set_context(session, actor=actor)
    entity = Entity(
        shortcode=code,
        legal_name=legal_name,
        display_name=display_name,
        kind=kind,
        formed_on=formed_on,
    )
    session.add(entity)
    session.flush()
    session.refresh(entity)
    return entity


def change_shortcode(
    session: Session,
    entity_id: uuid.UUID,
    new_shortcode: str,
    *,
    reason: str,
    actor: str | None = None,
) -> Entity:
    """Change an entity's code. The old code is retired, kept and never reassigned."""
    if not reason or not reason.strip():
        raise ValueError("a reason is required to change a shortcode")
    code = normalise_shortcode(new_shortcode)
    entity = session.get(Entity, entity_id)
    if entity is None:
        raise LookupError(f"no entity {entity_id}")
    if entity.shortcode == code:
        return entity
    _ensure_never_assigned(session, code)
    set_context(session, actor=actor, reason=reason.strip())
    entity.shortcode = code
    session.flush()
    session.refresh(entity)
    return entity


def shortcode_at(session: Session, entity_id: uuid.UUID, at: datetime) -> str | None:
    """The code in force for an entity at a moment: the code a document filed then carries."""
    return session.execute(
        text("SELECT entity.shortcode_at(:e, :t)"), {"e": entity_id, "t": at}
    ).scalar_one()


def record_ownership(
    session: Session,
    *,
    parent_id: uuid.UUID,
    child_id: uuid.UUID,
    percentage: Decimal | str,
    start: date,
    end: date | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Ownership:
    """Record that parent holds percentage of child from start (inclusive) to end
    (exclusive, open if None). Totals and cycles are checked at commit."""
    set_context(session, actor=actor)
    row = Ownership(
        parent_id=parent_id,
        child_id=child_id,
        percentage=Decimal(percentage),
        valid=Range(start, end, bounds="[)"),
        note=note,
    )
    session.add(row)
    session.flush()
    return row


@dataclass(frozen=True)
class Holding:
    parent_id: uuid.UUID
    child_id: uuid.UUID
    percentage: Decimal
    depth: int


def ownership_on(session: Session, root_id: uuid.UUID, on: date) -> list[Holding]:
    """Every entity beneath root on a date, with its direct holder and depth."""
    rows = session.execute(
        text(
            """
            WITH RECURSIVE tree (parent_id, child_id, percentage, depth) AS (
                SELECT parent_id, child_id, percentage, 1 FROM entity.ownership
                 WHERE parent_id = :root AND valid @> CAST(:on AS date)
                UNION ALL
                SELECT o.parent_id, o.child_id, o.percentage, t.depth + 1
                  FROM entity.ownership o JOIN tree t ON o.parent_id = t.child_id
                 WHERE o.valid @> CAST(:on AS date)
            )
            SELECT parent_id, child_id, percentage, depth FROM tree ORDER BY depth, child_id
            """
        ),
        {"root": root_id, "on": on},
    ).all()
    return [Holding(*r) for r in rows]


def find_by_shortcode(session: Session, code: str) -> Entity | None:
    return session.scalars(
        select(Entity).where(Entity.shortcode == normalise_shortcode(code))
    ).one_or_none()
