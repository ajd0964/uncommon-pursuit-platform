"""Canon standards as data. The platform reads every canon-set target (a response clock, a
per-incident guideline, a rights deadline) from governance.standard, so a change to the
canon is a change to one row, traceable to the document, version and section."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


class StandardMissing(LookupError):
    """No standard with that code is in force on that date."""


@dataclass(frozen=True)
class Standard:
    code: str
    name: str
    domain: str
    response_target: timedelta | None
    response_act: str | None
    response_before: bool
    resolution_rule: str | None
    resolution_target: timedelta | None
    resolution_share: Decimal | None
    amount: Decimal | None
    accountable_seat: str | None
    canon_document: str
    canon_version: str
    canon_section: str
    canon_text: str

    @property
    def citation(self) -> str:
        return f"{self.canon_document} {self.canon_version} {self.canon_section}"


def standard_at(session: Session, code: str, on: date | None = None) -> Standard:
    try:
        with session.begin_nested():
            row = (
                session.execute(
                    text("SELECT * FROM governance.standard_at(:c, coalesce(:d, current_date))"),
                    {"c": code, "d": on},
                )
                .mappings()
                .one()
            )
    except DBAPIError as exc:
        if "no standard" in str(exc.orig):
            raise StandardMissing(f"no standard {code!r} in force on {on or 'today'}") from exc
        raise
    return Standard(**{f: row[f] for f in Standard.__dataclass_fields__})
