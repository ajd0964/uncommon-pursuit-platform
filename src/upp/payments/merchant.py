"""Each community onboarded as a sponsored merchant before it takes a card (decision 0034).

A community is ready when the facts the sponsor bank will ask for are on file: the legal
entity and its tax id (last four only), the account settlement is paid into, the expected
annual card volume and largest single payment, and the people who own or control it, at
least one of whom controls it. Then the office turns card payments on. Expected volume above
$1,000,000 a year flags the community to sign its own agreement with the acquirer.

Rulings held for the owner's veto: only the last four digits of the tax id are kept here
(the full number goes to the sponsor bank, not the platform); owners of 25% or more and one
controlling person are asked for, in the manner of US beneficial-ownership practice; the
office can turn cards off at any time.
"""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

DIRECT_AGREEMENT_ABOVE = Decimal("1000000")


class OnboardingRefused(ValueError):
    pass


def merchant(conn, property_id: uuid.UUID) -> dict | None:
    row = (
        conn.execute(
            text("SELECT * FROM payments.merchant WHERE property_id = :p"), {"p": property_id}
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def owners(conn, property_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT * FROM payments.merchant_owner WHERE property_id = :p "
                "AND removed_at IS NULL ORDER BY ownership_pct DESC, added_at"
            ),
            {"p": property_id},
        ).mappings()
    ]


def missing(conn, property_id: uuid.UUID) -> list[str]:
    """What the sponsor bank still needs before this community may take a card."""
    m = merchant(conn, property_id)
    if m is None:
        return [
            "Legal name",
            "Tax id",
            "Settlement account",
            "Expected card volume",
            "Largest payment",
            "Owners and a controlling person",
        ]
    out = []
    if not m["legal_name"]:
        out.append("Legal name")
    if not m["tax_id_last4"]:
        out.append("Tax id")
    if not m["settlement_account_id"]:
        out.append("Settlement account")
    if m["annual_card_volume"] is None:
        out.append("Expected card volume")
    if m["largest_payment"] is None:
        out.append("Largest payment")
    people = owners(conn, property_id)
    if not people:
        out.append("Owners and a controlling person")
    elif not any(p["controls"] for p in people):
        out.append("A controlling person")
    return out


def _money(value: str | None) -> Decimal | None:
    if value is None or not str(value).strip():
        return None
    try:
        v = Decimal(str(value).replace(",", "").replace("$", "").strip()).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise OnboardingRefused("Amounts must be numbers.") from None
    if v < 0:
        raise OnboardingRefused("Amounts cannot be negative.")
    return v


def save(conn, property_id: uuid.UUID, form: dict) -> None:
    tax = (form.get("tax_id_last4") or "").strip() or None
    if tax is not None and not (tax.isdigit() and len(tax) == 4):
        raise OnboardingRefused("Enter only the last four digits of the tax id.")
    account = form.get("settlement_account_id") or None
    if account:
        ok = conn.execute(
            text(
                "SELECT 1 FROM ledger.bank_account WHERE id = :b AND entity_id = :p "
                "AND purpose = 'operating' AND closed_on IS NULL"
            ),
            {"b": account, "p": property_id},
        ).scalar()
        if not ok:
            raise OnboardingRefused("Settlement goes to one of the community's operating accounts.")
    largest = _money(form.get("largest_payment"))
    if largest is not None and largest <= 0:
        raise OnboardingRefused("The largest payment must be more than zero.")
    conn.execute(
        text(
            "INSERT INTO payments.merchant (property_id, legal_name, doing_business_as, "
            "tax_id_last4, settlement_account_id, annual_card_volume, largest_payment) "
            "VALUES (:p, :ln, :dba, :tax, :acct, :vol, :big) ON CONFLICT (property_id) DO "
            "UPDATE SET legal_name = EXCLUDED.legal_name, doing_business_as = "
            "EXCLUDED.doing_business_as, tax_id_last4 = EXCLUDED.tax_id_last4, "
            "settlement_account_id = EXCLUDED.settlement_account_id, annual_card_volume = "
            "EXCLUDED.annual_card_volume, largest_payment = EXCLUDED.largest_payment, "
            "updated_at = clock_timestamp(), updated_by = governance.current_actor()"
        ),
        {
            "p": property_id,
            "ln": (form.get("legal_name") or "").strip() or None,
            "dba": (form.get("doing_business_as") or "").strip() or None,
            "tax": tax,
            "acct": account,
            "vol": _money(form.get("annual_card_volume")),
            "big": largest,
        },
    )


def add_owner(conn, property_id: uuid.UUID, form: dict) -> None:
    if merchant(conn, property_id) is None:
        raise OnboardingRefused("Save the community's details first.")
    name = (form.get("name") or "").strip()
    try:
        pct = Decimal((form.get("ownership_pct") or "0").strip() or "0")
    except InvalidOperation:
        pct = Decimal(-1)
    if not name or not 0 <= pct <= 100:
        raise OnboardingRefused("Each person needs a name and an ownership share from 0 to 100.")
    total = sum((p["ownership_pct"] for p in owners(conn, property_id)), Decimal(0))
    if total + pct > 100:
        raise OnboardingRefused("Ownership shares cannot add up to more than 100%.")
    conn.execute(
        text(
            "INSERT INTO payments.merchant_owner (property_id, name, title, ownership_pct, "
            "controls) VALUES (:p, :n, :t, :pct, :c)"
        ),
        {
            "p": property_id,
            "n": name,
            "t": (form.get("title") or "").strip() or None,
            "pct": pct,
            "c": form.get("controls") == "yes",
        },
    )


def remove_owner(conn, property_id: uuid.UUID, owner_id: uuid.UUID) -> None:
    conn.execute(
        text(
            "UPDATE payments.merchant_owner SET removed_at = clock_timestamp() WHERE id = :o "
            "AND property_id = :p AND removed_at IS NULL"
        ),
        {"o": owner_id, "p": property_id},
    )


def set_accepting(conn, property_id: uuid.UUID, on: bool) -> None:
    if on:
        gaps = missing(conn, property_id)
        if gaps:
            raise OnboardingRefused("Still needed: " + ", ".join(gaps).lower() + ".")
    conn.execute(
        text(
            "UPDATE payments.merchant SET accepts_cards = :on, updated_at = clock_timestamp(), "
            "updated_by = governance.current_actor() WHERE property_id = :p"
        ),
        {"on": on, "p": property_id},
    )


def accepts_cards(conn, property_id: uuid.UUID) -> bool:
    return bool(
        conn.execute(
            text("SELECT accepts_cards FROM payments.merchant WHERE property_id = :p"),
            {"p": property_id},
        ).scalar()
    )
