"""Acts on a service request that more than one door performs (decision 0065).

The team console, the field app and the API resolve a request the same way: preventive work
is finished by completing its checklist (decision 0043), anything else by recording the
resolution. Keeping the rule here means no door can resolve a request by a shorter path."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from upp.service import pm
from upp.service.service import resolve


def resolve_request(
    session: Session, issue_id: uuid.UUID, *, note: str, by_party: uuid.UUID | None
) -> bool | None:
    """Resolve the request. Returns whether the resolution clock was met (None when the
    request was preventive work, which carries no resolution clock of its own). Raises
    pm.ChecklistOpen when preventive work still has unmarked steps."""
    pmo = pm.occurrence_for_issue(session, issue_id)
    if pmo and pmo["completed_at"] is None and pmo["skipped_at"] is None:
        pm.complete(session, pmo["id"], by_party=by_party, words=note)
        return None
    return resolve(session, issue_id, note=note, by_party=by_party)
