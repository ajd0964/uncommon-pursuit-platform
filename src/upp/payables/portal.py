"""The vendor portal (decision 0066): a vendor's own people set up electronic payment.

The team invites a person who acts for a vendor. The invitation link lets them set a
password and an authenticator, once. Signed in to the vendor door, a contact who manages
payments puts a bank account on file for direct deposit and agrees to the ACH credit
authorization. The account goes through the same control as one the office enters
(decision 0050): sealed in the vault, confirmed by a second person on our team who calls the
number on the vendor register, unusable for 72 hours after that call, and paid only through
a payment request that two people approve. The vendor is told at the email on the register.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from secrets import token_urlsafe

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.comms.providers import Sender
from upp.db import set_context
from upp.identity import secrets
from upp.identity.service import create_person, enroll_totp, grant_role
from upp.payables import service as ap

INVITATION_DAYS = 7

# The ACH credit authorization the vendor agrees to, word for word. A change of wording is a
# new version; each agreement keeps the words it was given.
AUTH_VERSION = "2026-12-09"
AUTH_WORDING = (
    "I authorize {payer} to pay {vendor} by ACH credit to the bank account {account}, "
    "and, if a payment is made in error, to correct it by debit or credit to that account "
    "under the Nacha Operating Rules. I confirm that I may act for {vendor} and that the "
    "account belongs to {vendor}. This authorization stays in effect until {vendor} replaces "
    "the account in this portal or tells {payer} in writing, with time for {payer} to act "
    "on it."
)


class Refused(Exception):
    pass


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


# The team's side ------------------------------------------------------------------------


def invite_contact(
    s: Session,
    *,
    vendor_id,
    given_name: str,
    family_name: str,
    email: str,
    by_party,
    now: datetime,
    manages_payments: bool = True,
    sender: Sender | None = None,
    base_url: str = "",
) -> str:
    """Add a person who acts for a vendor and send them a one-time link. Runs in the team
    door's transaction, so row-level security keeps it to the team's own vendors. Returns
    the token (sent once; only its digest is stored)."""
    given_name, family_name = (given_name or "").strip(), (family_name or "").strip()
    email = (email or "").strip().lower()
    if not given_name or not family_name or "@" not in email:
        raise Refused("Give the person's name and email.")
    v = (
        s.execute(
            text(
                "SELECT v.id, v.home_property_id, p.organization_name AS name "
                "FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
                "WHERE v.id = :v AND v.retired_at IS NULL"
            ),
            {"v": vendor_id},
        )
        .mappings()
        .one_or_none()
    )
    if v is None:
        raise Refused("No such vendor.")
    taken = s.execute(
        text("SELECT 1 FROM identity.user_account WHERE login = :l"), {"l": email}
    ).scalar()
    if taken:
        raise Refused("That email already signs in here.")
    set_context(s, actor=f"party:{by_party}")
    person = create_person(s, given_name, family_name, registered_at=v["home_property_id"])
    grant_role(s, person, "vendor_contact", v["home_property_id"], start=now)
    account = s.execute(
        text(
            "INSERT INTO identity.user_account (party_id, login, password_hash) "
            "VALUES (:p, :l, NULL) RETURNING id"
        ),
        {"p": person, "l": email},
    ).scalar_one()
    s.execute(
        text(
            "INSERT INTO service.vendor_contact (vendor_id, party_id, manages_payments, "
            "added_by_party) VALUES (:v, :p, :m, :b)"
        ),
        {"v": vendor_id, "p": person, "m": manages_payments, "b": by_party},
    )
    token = token_urlsafe(32)
    s.execute(
        text(
            "INSERT INTO identity.invitation (user_account_id, door, token_hash, "
            "invited_by_party, created_at, expires_at) VALUES (:a, 'vendor', :h, :b, :n, :x)"
        ),
        {
            "a": account,
            "h": _hash(token),
            "b": by_party,
            "n": now,
            "x": now + timedelta(days=INVITATION_DAYS),
        },
    )
    sender = sender or Sender()
    body = (
        f"Hello {given_name},\n\nYou have been invited to the vendor portal for {v['name']}. "
        f"There you can set up direct deposit for your payments and see where each invoice "
        f"stands.\n\nSet your password here within {INVITATION_DAYS} days:\n"
        f"{base_url}/welcome/{token}\n\nIf you were not expecting this, you can ignore it."
    )
    outcome = sender.send("email", email, body, "Your vendor portal invitation")
    s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, channel, direction, purpose, "
            "to_value, from_value, subject, body, status, status_reason, provider, "
            "provider_id) VALUES (:prop, :p, 'email', 'out', 'account', :to, :fr, :sub, "
            ":b, :st, :why, :pv, :pid)"
        ),
        {
            "prop": v["home_property_id"],
            "p": person,
            "to": email,
            "fr": outcome.from_value,
            "sub": "Your vendor portal invitation",
            # The link is a credential: the record keeps the words without it.
            "b": body.replace(token, "…"),
            "st": outcome.status,
            "why": outcome.reason,
            "pv": outcome.provider,
            "pid": outcome.provider_id,
        },
    )
    return token


def end_contact(s: Session, contact_id, *, why: str, by_party) -> None:
    """A person no longer acts for the vendor: the contact ends and the login is disabled."""
    why = (why or "").strip()
    if len(why) < 3:
        raise Refused("Say why the person no longer acts for the vendor.")
    set_context(s, actor=f"party:{by_party}")
    party = s.execute(
        text(
            "UPDATE service.vendor_contact SET ended_at = clock_timestamp(), ended_why = :w "
            "WHERE id = :c AND ended_at IS NULL RETURNING party_id"
        ),
        {"w": why, "c": contact_id},
    ).scalar()
    if party is None:
        raise Refused("That contact has already ended.")
    s.execute(
        text(
            "UPDATE identity.user_account SET disabled_at = clock_timestamp() "
            "WHERE party_id = :p AND disabled_at IS NULL"
        ),
        {"p": party},
    )


def contacts(s: Session, vendor_id) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT c.id, c.party_id, c.manages_payments, c.added_at, c.ended_at, "
                "c.ended_why, p.given_name, p.family_name, a.login, a.last_sign_in_at, "
                "(SELECT max(i.used_at) FROM identity.invitation i "
                " WHERE i.user_account_id = a.id) AS accepted_at, "
                "(SELECT max(i.expires_at) FROM identity.invitation i "
                " WHERE i.user_account_id = a.id) AS invite_expires "
                "FROM service.vendor_contact c JOIN identity.party p ON p.id = c.party_id "
                "LEFT JOIN identity.user_account a ON a.party_id = c.party_id "
                "WHERE c.vendor_id = :v ORDER BY c.ended_at IS NOT NULL, c.added_at"
            ),
            {"v": vendor_id},
        ).mappings()
    ]


# The invitation (runs as the sign-in role) -------------------------------------------------


def invitation(s: Session, token: str, now: datetime) -> dict | None:
    """The account an unused, unexpired invitation belongs to."""
    row = (
        s.execute(
            text(
                "SELECT i.id, i.user_account_id, i.door, a.login, a.mfa_required "
                "FROM identity.invitation i "
                "JOIN identity.user_account a ON a.id = i.user_account_id "
                "WHERE i.token_hash = :h AND i.used_at IS NULL AND i.expires_at > :n "
                "AND a.disabled_at IS NULL"
            ),
            {"h": _hash(token or ""), "n": now},
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


def set_password(s: Session, token: str, password: str, now: datetime):
    """Set the invited person's password. Returns (account_id, authenticator_id, secret)
    where the account needs a second factor, so the page can show the key once; the
    invitation stays open until the code is confirmed. Otherwise closes the invitation."""
    inv = invitation(s, token, now)
    if inv is None:
        raise Refused("This link has expired or was already used.")
    problems = secrets.password_problems(password or "", login=inv["login"] or "")
    if problems:
        raise Refused(" ".join(problems))
    s.execute(
        text("UPDATE identity.user_account SET password_hash = :h WHERE id = :a"),
        {"h": secrets.hash_password(password), "a": inv["user_account_id"]},
    )
    if not inv["mfa_required"]:
        _close(s, inv["id"], now)
        return inv["user_account_id"], None, None
    s.execute(
        text(
            "UPDATE identity.authenticator SET retired_at = clock_timestamp() "
            "WHERE user_account_id = :a AND confirmed_at IS NULL AND retired_at IS NULL"
        ),
        {"a": inv["user_account_id"]},
    )
    auth_id, secret = enroll_totp(s, inv["user_account_id"])
    return inv["user_account_id"], auth_id, secret


def confirm_authenticator(
    s: Session, token: str, auth_id, code: str, now: datetime, *, at: float | None = None
) -> bool:
    from upp.identity.service import confirm_totp

    inv = invitation(s, token, now)
    if inv is None:
        raise Refused("This link has expired or was already used.")
    owner = s.execute(
        text("SELECT user_account_id FROM identity.authenticator WHERE id = :i"), {"i": auth_id}
    ).scalar()
    if owner != inv["user_account_id"]:
        raise Refused("This link has expired or was already used.")
    if not confirm_totp(s, auth_id, (code or "").strip(), at=at):
        return False
    _close(s, inv["id"], now)
    return True


def _close(s: Session, invitation_id, now: datetime) -> None:
    s.execute(
        text("UPDATE identity.invitation SET used_at = :n WHERE id = :i"),
        {"n": now, "i": invitation_id},
    )


# The vendor's side ------------------------------------------------------------------------


def authorization_words(payer: str, vendor: str, last4: str | None = None) -> str:
    account = f"ending {last4}" if last4 else "entered above"
    return AUTH_WORDING.format(payer=payer, vendor=vendor, account=account)


def payer_name(conn, property_id) -> str:
    return (
        conn.execute(
            text("SELECT coalesce(display_name, legal_name) FROM entity.entity WHERE id = :p"),
            {"p": property_id},
        ).scalar()
        or "the community"
    )


def set_up_payment(
    engine: Engine,
    *,
    vendor: dict,
    contact_party,
    routing: str,
    account: str,
    account_confirm: str,
    account_type: str,
    holder_name: str,
    agreed: bool,
    from_address: str | None = None,
    sender: Sender | None = None,
) -> uuid.UUID:
    """The vendor puts its bank account on file for direct deposit. `vendor` is a row of
    payables.my_vendors() for the signed-in contact, which the door has already confirmed
    manages payments. The account then waits for our call-back and the 72-hour hold."""
    if not vendor.get("manages_payments"):
        raise Refused("Only a contact who manages payments can set this up.")
    if (account or "").strip() != (account_confirm or "").strip():
        raise Refused("The two account numbers do not match.")
    if not agreed:
        raise Refused("Agree to the authorization to be paid by direct deposit.")
    holder_name = (holder_name or "").strip()
    try:
        bank_id = ap.add_bank(
            engine,
            vendor_id=vendor["vendor_id"],
            property_id=vendor["property_id"],
            routing=(routing or "").strip(),
            account=(account or "").strip(),
            account_type=account_type,
            holder_name=holder_name,
            source="portal",
            by_party=contact_party,
            sender=sender,
        )
    except (ap.Refused, ap.vault_bank.BankRefused) as e:
        raise Refused(str(e)) from e
    with engine.begin() as conn:
        set_context(conn, actor=f"party:{contact_party}")
        last4 = conn.execute(
            text(
                "SELECT f.last4 FROM payables.vendor_bank b "
                "CROSS JOIN LATERAL vault.bank_facts(b.token) f WHERE b.id = :b"
            ),
            {"b": bank_id},
        ).scalar_one()
        words = authorization_words(payer_name(conn, vendor["property_id"]), vendor["name"], last4)
        conn.execute(
            text(
                "INSERT INTO payables.ach_authorization (vendor_id, bank_id, by_party, "
                "wording_version, wording, from_address) VALUES (:v, :b, :p, :ver, :w, :ip)"
            ),
            {
                "v": vendor["vendor_id"],
                "b": bank_id,
                "p": contact_party,
                "ver": AUTH_VERSION,
                "w": words,
                "ip": from_address,
            },
        )
    return bank_id


STAGE_FOR_VENDOR = {
    "received": "Received",
    "approved": "Approved",
    "entered": "Approved",
    "requested": "Scheduled for payment",
    "payment_approved": "Scheduled for payment",
    "issued": "Payment sent",
    "paid": "Paid",
    "held": "On hold",
}


def bank_state(bank: dict | None, now: datetime) -> str:
    """none, waiting_call, hold, ready: what the vendor sees about its account."""
    if bank is None:
        return "none"
    if bank["verified_at"] is None:
        return "waiting_call"
    if bank["usable_from"] > now:
        return "hold"
    return "ready"
