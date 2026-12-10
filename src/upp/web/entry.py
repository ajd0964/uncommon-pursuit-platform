"""What every data entry screen shares (decision 0073).

A form is read, checked here in plain words, and written inside a savepoint, so a rule the
database enforces (a shortcode used before, two leases on one unit, a percentage over 100)
comes back to the same form with the reason and what was typed, never as an error page."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy.exc import DBAPIError

from upp.web.core import Door

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Refused(ValueError):
    """A form that cannot be saved, with the reason in words for the person."""


def text_of(form: dict, key: str, limit: int = 200) -> str | None:
    value = (form.get(key) or "").strip()
    return value[:limit] or None


def need(form: dict, key: str, what: str, limit: int = 200) -> str:
    value = text_of(form, key, limit)
    if not value:
        raise Refused(f"Please give the {what}.")
    return value


def day_of(form: dict, key: str, what: str, required: bool = False) -> date | None:
    raw = (form.get(key) or "").strip()
    if not raw:
        if required:
            raise Refused(f"Please give the {what}.")
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise Refused(f"The {what} is not a date.") from None


def money_of(form: dict, key: str, what: str, required: bool = False) -> Decimal | None:
    raw = (form.get(key) or "").replace("$", "").replace(",", "").strip()
    if not raw:
        if required:
            raise Refused(f"Please give the {what}.")
        return None
    try:
        value = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise Refused(f"The {what} must be an amount, such as 1250.00.") from None
    if value <= 0:
        raise Refused(f"The {what} must be more than zero.")
    return value


def int_of(form: dict, key: str, what: str, lo: int, hi: int) -> int | None:
    raw = (form.get(key) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise Refused(f"The {what} must be a whole number.") from None
    if not lo <= value <= hi:
        raise Refused(f"The {what} must be from {lo} to {hi}.")
    return value


def email_of(form: dict, key: str) -> str | None:
    value = text_of(form, key, 254)
    if value and not EMAIL.match(value):
        raise Refused("The email address is not a whole address, such as name@example.com.")
    return value


def database_words(exc: DBAPIError) -> str:
    """The database's own reason, which the platform's rules write for people."""
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    primary = getattr(diag, "message_primary", None) or str(orig or exc).splitlines()[0]
    words = {
        "occupancy_claim_no_double_booking": "That unit is already held for part of those dates.",
        "lot_holds_one_home": "That home site already holds a home on that date.",
        "home_in_one_place": "That home is already placed on a home site on that date.",
        "home_serial_number_key": "A home with that serial number is already on the register.",
        "space_property_id_code_key": "Another unit at this property already uses that code.",
        "space_category_property_id_code_key": "Another unit type already uses that code.",
        "entity_shortcode_in_force_unique": "That shortcode is in use by another entity.",
        "shortcode_assignment_pkey": "That shortcode has been used before and is never reused.",
        "ownership_pair_no_overlap": "That ownership overlaps one already recorded.",
        "agreement_property_id_reference_key": "Another agreement here already has that reference.",
        "contact_point_live_unique": "That contact detail is already on file for this person.",
    }
    constraint = getattr(diag, "constraint_name", None)
    if constraint in words:
        return words[constraint]
    primary = primary[0].upper() + primary[1:] if primary else "The change was refused."
    return primary if primary.endswith(".") else primary + "."


@contextmanager
def attempt(d: Door):
    """Run the writes in a savepoint; a refusal by the database becomes Refused."""
    try:
        with d.session.begin_nested():
            yield
    except DBAPIError as exc:
        raise Refused(database_words(exc)) from None


def person_name(row) -> str:
    if row.get("organization_name"):
        return row["organization_name"]
    return " ".join(x for x in (row.get("given_name"), row.get("family_name")) if x) or "Unnamed"
