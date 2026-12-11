"""A sign-in by invitation, on any door (decision 0082).

The team gives a person a sign-in without ever knowing their password: the platform makes
the account with no password and emails a one-time link, good for seven days, that lets the
person choose a password and, where the account asks for one, set up an authenticator. It
is the vendor portal's invitation (decision 0066), opened to the resident door (a household
member reaching the portal, so a new lease can be signed there) and the team door (a new
team member). Only the SHA-256 of the link's token is kept; the record of the email keeps
the words without the link.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from secrets import token_urlsafe

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import Sender

INVITATION_DAYS = 7
DOORS = ("resident", "team")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SUBJECTS = {
    "resident": "Your resident portal invitation",
    "team": "Your team sign-in invitation",
}
WHAT = {
    "resident": (
        "You have been invited to the resident portal for {place}. There you can sign your "
        "lease, pay, ask for service and see your account."
    ),
    "team": "You have been invited to the team console for {place}.",
}


class Refused(Exception):
    pass


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def account_of(s: Session, party) -> dict | None:
    row = (
        s.execute(
            text(
                # The team cannot read password hashes (decision 0004), so a sign-in counts
                # as set up once it has been used, or an invitation to it was accepted, or
                # it was made without one (the demonstration and the vendor portal's own).
                "SELECT a.id, a.login, a.disabled_at, a.last_sign_in_at, "
                "(a.last_sign_in_at IS NOT NULL OR EXISTS (SELECT 1 FROM identity.invitation "
                " i WHERE i.user_account_id = a.id AND i.used_at IS NOT NULL) OR NOT EXISTS "
                " (SELECT 1 FROM identity.invitation i WHERE i.user_account_id = a.id)) "
                "AS has_password, "
                "(SELECT max(i.expires_at) FROM identity.invitation i "
                " WHERE i.user_account_id = a.id AND i.used_at IS NULL) AS invite_expires "
                "FROM identity.user_account a WHERE a.party_id = :p"
            ),
            {"p": party},
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


def invite(
    s: Session,
    *,
    party,
    email: str,
    door: str,
    given_name: str,
    place: str,
    property_id,
    by_party,
    now: datetime,
    sender: Sender | None = None,
    base_url: str = "",
) -> str:
    """Give `party` a sign-in at `email` and send the one-time link, or send a fresh link
    to a sign-in that has not been set up yet. Runs in the caller's team transaction, so
    row-level security keeps it to people the caller's team reaches. Returns the token
    (sent once; only its digest is stored)."""
    if door not in DOORS:
        raise Refused("Choose the door the sign-in opens.")
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        raise Refused("Give the person's email address.")
    existing = account_of(s, party)
    if existing is not None:
        if existing["has_password"]:
            raise Refused("This person already signs in.")
        if existing["disabled_at"] is not None:
            raise Refused("This sign-in was turned off. Ask the Principal to restore it.")
        account = existing["id"]
        email = existing["login"]
    else:
        taken = s.execute(
            text("SELECT 1 FROM identity.user_account WHERE login = :l"), {"l": email}
        ).scalar()
        if taken:
            raise Refused("That email already signs in here as someone else.")
        account = s.execute(
            text(
                "INSERT INTO identity.user_account (party_id, login, password_hash) "
                "VALUES (:p, :l, NULL) RETURNING id"
            ),
            {"p": party, "l": email},
        ).scalar_one()
    token = token_urlsafe(32)
    s.execute(
        text(
            "INSERT INTO identity.invitation (user_account_id, door, token_hash, "
            "invited_by_party, created_at, expires_at) VALUES (:a, :d, :h, :b, :n, :x)"
        ),
        {
            "a": account,
            "d": door,
            "h": _hash(token),
            "b": by_party,
            "n": now,
            "x": now + timedelta(days=INVITATION_DAYS),
        },
    )
    sender = sender or Sender()
    subject = SUBJECTS[door]
    body = (
        f"Hello {given_name},\n\n{WHAT[door].format(place=place)}\n\n"
        f"Choose your password here within {INVITATION_DAYS} days:\n"
        f"{base_url}/welcome/{token}\n\nIf you were not expecting this, you can ignore it."
    )
    outcome = sender.send("email", email, body, subject)
    s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, channel, direction, purpose, "
            "to_value, from_value, subject, body, status, status_reason, provider, "
            "provider_id) VALUES (:prop, :p, 'email', 'out', 'account', :to, :fr, :sub, "
            ":b, :st, :why, :pv, :pid)"
        ),
        {
            "prop": property_id,
            "p": party,
            "to": email,
            "fr": outcome.from_value,
            "sub": subject,
            # The link is a credential: the record keeps the words without it.
            "b": body.replace(token, "…"),
            "st": outcome.status,
            "why": outcome.reason,
            "pv": outcome.provider,
            "pid": outcome.provider_id,
        },
    )
    return token
