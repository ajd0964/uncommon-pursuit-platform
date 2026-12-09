"""Identity operations over the identity schema. The database enforces the rules; these
functions set audit context and keep call sites short."""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp import crypto
from upp.db import set_context
from upp.identity import secrets

# How long a sign-in lasts before the person must sign in again. One shift, as a ruling
# held for the Principal's veto (decision 0004); the doors' refresh flow arrives with the
# service API (E03).
SESSION_TTL = timedelta(hours=8)

# Decision 0062 (security hardening, part 1), rulings held for the Principal's veto.
# A session unused this long signs nobody in (NIST SP 800-53 AC-12, SP 800-171 3.1.11).
TEAM_IDLE_LIMIT = timedelta(minutes=15)
RESIDENT_IDLE_LIMIT = timedelta(minutes=30)
# Failed sign-ins (password or code) within the window that lock the account (AC-7), and for
# how long. The DISA application STIG's three attempts in fifteen minutes.
LOCK_AFTER = 3
LOCK_WINDOW = timedelta(minutes=15)
LOCK_FOR = timedelta(minutes=30)
# Sessions one account may hold at once (AC-10); a new sign-in ends the oldest beyond it.
MAX_SESSIONS = 3


class PasswordRefused(ValueError):
    """A new password fails the policy; the message is for the person choosing it."""


def _one(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def create_person(
    session: Session,
    given_name: str,
    family_name: str,
    *,
    preferred_name: str | None = None,
    registered_at: uuid.UUID | None = None,
) -> uuid.UUID:
    """A new person. `registered_at` is the entity (usually a property) whose team first
    recorded them; under row-level security a team may only register people at its own
    properties, and sees them from that moment."""
    return _one(
        session,
        "INSERT INTO identity.party (kind, given_name, family_name, preferred_name, "
        "registered_entity_id) VALUES ('person', :g, :f, :p, :e) RETURNING id",
        g=given_name,
        f=family_name,
        p=preferred_name,
        e=registered_at,
    )


def create_organization(
    session: Session, name: str, *, registered_at: uuid.UUID | None = None
) -> uuid.UUID:
    return _one(
        session,
        "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
        "VALUES ('organization', :n, :e) RETURNING id",
        n=name,
        e=registered_at,
    )


def merge_parties(
    session: Session, merged: uuid.UUID, survivor: uuid.UUID, *, reason: str, actor: str
) -> None:
    set_context(session, actor=actor)
    session.execute(
        text("SELECT identity.merge_party(:m, :s, :r)"), {"m": merged, "s": survivor, "r": reason}
    )


def close_of_day(day: date, tz: str) -> datetime:
    """The first instant after `day` ends in the property's time zone."""
    return datetime.combine(day + timedelta(days=1), time(0), ZoneInfo(tz))


def grant_role(
    session: Session,
    party: uuid.UUID,
    role: str,
    entity: uuid.UUID,
    *,
    start: datetime,
    end: datetime | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    set_context(session, actor=actor)
    return _one(
        session,
        "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
        "VALUES (:p, :r, :e, tstzrange(:s, :x, '[)')) RETURNING id",
        p=party,
        r=role,
        e=entity,
        s=start,
        x=end,
    )


def end_role(session: Session, role_id: uuid.UUID, *, at: datetime) -> None:
    session.execute(
        text(
            "UPDATE identity.party_role SET valid = tstzrange(lower(valid), :at, '[)') "
            "WHERE id = :id"
        ),
        {"id": role_id, "at": at},
    )


def record_consent(
    session: Session,
    party: uuid.UUID,
    purpose: str,
    *,
    granted: bool,
    evidence: str,
    channel: str | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    set_context(session, actor=actor)
    return _one(
        session,
        "INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence) "
        "VALUES (:p, :u, :c, :g, :e) RETURNING id",
        p=party,
        u=purpose,
        c=channel,
        g=granted,
        e=evidence,
    )


def has_consent(session: Session, party: uuid.UUID, purpose: str, channel: str) -> bool:
    return _one(session, "SELECT identity.has_consent(:p, :u, :c)", p=party, u=purpose, c=channel)


# Sign-in ----------------------------------------------------------------------------------


def create_account(
    session: Session, party: uuid.UUID, login: str, password: str, *, n: int | None = None
) -> uuid.UUID:
    """A sign-in for a person. The password must meet the policy (secrets.password_problems)."""
    problems = secrets.password_problems(password, login=login)
    if problems:
        raise PasswordRefused(" ".join(problems))
    pw = secrets.hash_password(password, **({"n": n} if n else {}))
    return _one(
        session,
        "INSERT INTO identity.user_account (party_id, login, password_hash) "
        "VALUES (:p, lower(btrim(:l)), :h) RETURNING id",
        p=party,
        l=login,
        h=pw,
    )


def _totp_binding(account: uuid.UUID) -> bytes:
    """Associated data for a sealed TOTP secret: it opens only on its own account."""
    return b"identity.authenticator:" + account.bytes


def _open_totp(account: uuid.UUID, sealed: bytes) -> bytes:
    return crypto.open_sealed(bytes(sealed), bound_to=_totp_binding(account))


def enroll_totp(session: Session, account: uuid.UUID) -> tuple[uuid.UUID, bytes]:
    """A new, unconfirmed TOTP authenticator. The secret is returned once, to show the
    person as a QR code; it is stored only sealed (crypto.seal)."""
    secret = secrets.new_totp_secret()
    auth_id = _one(
        session,
        "INSERT INTO identity.authenticator (user_account_id, kind, secret) "
        "VALUES (:a, 'totp', :s) RETURNING id",
        a=account,
        s=crypto.seal(secret, bound_to=_totp_binding(account)),
    )
    return auth_id, secret


def confirm_totp(session: Session, authenticator: uuid.UUID, code: str, *, at: float | None = None):
    row = session.execute(
        text(
            "SELECT user_account_id, secret FROM identity.authenticator "
            "WHERE id = :i AND retired_at IS NULL"
        ),
        {"i": authenticator},
    ).one()
    step = secrets.match_totp(_open_totp(row.user_account_id, row.secret), code, at=at)
    if step is None:
        return False
    session.execute(
        text(
            "UPDATE identity.authenticator SET confirmed_at = clock_timestamp(), "
            "last_used_step = :s WHERE id = :i"
        ),
        {"s": step, "i": authenticator},
    )
    return True


_DUMMY: str | None = None


def _dummy_hash() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = secrets.hash_password("no such account")
    return _DUMMY


class SignIn(enum.StrEnum):
    OK = "ok"
    DENIED = "denied"
    NEEDS_CODE = "needs_code"
    NEEDS_ENROLMENT = "needs_enrolment"


@dataclass(frozen=True)
class SignInResult:
    outcome: SignIn
    account_id: uuid.UUID | None = None
    session_token: str | None = None
    session_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Client:
    """Where a sign-in came from, for the audit trail. Never used to decide anything."""

    ip: str | None = None
    agent: str | None = None


def _log(session: Session, kind: str, account, login, at, client: Client | None, detail=None):
    c = client or Client()
    session.execute(
        text("SELECT identity.log_auth_event(:k, :a, :l, :t, :ip, :ua, :d)"),
        {"k": kind, "a": account, "l": login, "t": at, "ip": c.ip, "ua": c.agent, "d": detail},
    )


def _record_failure(session: Session, acct, at: datetime, client: Client | None, kind: str):
    """Count a failed password or code; lock the account at the threshold."""
    recent = acct.last_failed_at is not None and at - acct.last_failed_at <= LOCK_WINDOW
    count = (acct.failed_attempts if recent else 0) + 1
    locked = at + LOCK_FOR if count >= LOCK_AFTER else None
    session.execute(
        text(
            "UPDATE identity.user_account SET failed_attempts = :n, last_failed_at = :t, "
            "locked_until = coalesce(:l, locked_until) WHERE id = :a"
        ),
        {"n": 0 if locked else count, "t": at, "l": locked, "a": acct.id},
    )
    _log(session, kind, acct.id, None, at, client)
    if locked:
        _log(session, "locked", acct.id, None, at, client, f"until {locked.isoformat()}")


def _open_session(
    session: Session,
    account: uuid.UUID,
    at: datetime,
    ttl: timedelta,
    client: Client | None,
    kind: str = "browser",
) -> tuple[str, uuid.UUID]:
    """A new session for the account on its channel (decision 0069). A browser session's idle
    limit is set by whether the person is on a team; an API session has none (its token's
    life bounds it). The oldest sessions beyond MAX_SESSIONS on the same channel are ended,
    never a personal API token. Returns the token once, and the session's id."""
    team = _one(session, "SELECT identity.account_is_team(:a, :t)", a=account, t=at)
    # API tokens carry a recognisable prefix so a leaked one can be found by a scanner.
    token = ("upp_" if kind == "api" else "") + token_urlsafe(32)
    session_id = session.execute(
        text(
            "INSERT INTO identity.app_session (user_account_id, token_hash, created_at, "
            "expires_at, last_seen_at, idle_limit, kind) VALUES (:a, "
            "sha256(convert_to(:t, 'UTF8')), :c, :x, :c, :i, :k) RETURNING id"
        ),
        {
            "a": account,
            "t": token,
            "c": at,
            "x": at + ttl,
            "i": None if kind == "api" else (TEAM_IDLE_LIMIT if team else RESIDENT_IDLE_LIMIT),
            "k": kind,
        },
    ).scalar()
    capped = session.execute(
        text(
            "UPDATE identity.app_session SET revoked_at = :t WHERE id IN ("
            " SELECT s.id FROM identity.app_session s WHERE s.user_account_id = :a"
            " AND s.kind = :k AND s.revoked_at IS NULL AND s.expires_at > :t"
            " AND NOT EXISTS (SELECT 1 FROM api.token pt WHERE pt.session_id = s.id"
            "                 AND pt.kind = 'personal')"
            " ORDER BY s.created_at DESC, s.id DESC OFFSET :m) RETURNING id"
        ),
        {"a": account, "t": at, "m": MAX_SESSIONS, "k": kind},
    ).all()
    if capped:
        _log(session, "session_capped", account, None, at, client, f"{len(capped)} ended")
    _log(session, "signed_in", account, None, at, client)
    return token, session_id


def sign_in(
    session: Session,
    login: str,
    password: str,
    code: str | None = None,
    *,
    now: datetime | None = None,
    session_ttl: timedelta = SESSION_TTL,
    client: Client | None = None,
    kind: str = "browser",
) -> SignInResult:
    """Password, then the person's roles, then the second factor. Every failure looks the
    same to the caller (DENIED), so a response never reveals which check failed, or that the
    account is locked.

    Runs as the sign-in role (upp_auth), the only role that may read password hashes and
    authenticators. On success it opens a session and returns its token once; the token is
    stored only as a SHA-256 digest, and row-level security reads the person from it. Every
    outcome is written to identity.auth_event (decision 0062).

    `kind` is the channel the session works on: "browser" for the cookie doors, "api" for
    the API (decision 0069). A session resolves only on its own channel. An API session has
    no idle limit (its token's life bounds it), and the cap on open sessions counts each
    channel apart and never ends a personal API token."""
    at = now or datetime.now(ZoneInfo("UTC"))
    acct = session.execute(
        text(
            "SELECT id, password_hash, mfa_required, failed_attempts, last_failed_at, "
            "locked_until FROM identity.user_account WHERE login = lower(btrim(:l)) FOR UPDATE"
        ),
        {"l": login},
    ).one_or_none()
    if acct is None or not acct.password_hash:
        secrets.verify_password(password, _dummy_hash())  # same cost as a real check
        _log(session, "denied_password", acct.id if acct else None, login, at, client)
        return SignInResult(SignIn.DENIED)
    if acct.locked_until is not None and acct.locked_until > at:
        secrets.verify_password(password, _dummy_hash())
        _log(session, "denied_locked", acct.id, None, at, client)
        return SignInResult(SignIn.DENIED)
    if not secrets.verify_password(password, acct.password_hash):
        _record_failure(session, acct, at, client, "denied_password")
        return SignInResult(SignIn.DENIED)
    if not _one(session, "SELECT identity.may_sign_in(:a, :t)", a=acct.id, t=at):
        _log(session, "denied_role", acct.id, None, at, client)
        return SignInResult(SignIn.DENIED)

    if acct.mfa_required:
        auth = session.execute(
            text(
                "SELECT id, user_account_id, secret, last_used_step FROM identity.authenticator "
                "WHERE user_account_id = :a AND confirmed_at IS NOT NULL AND retired_at IS NULL "
                "ORDER BY confirmed_at DESC LIMIT 1 FOR UPDATE"
            ),
            {"a": acct.id},
        ).one_or_none()
        if auth is None:
            _log(session, "needs_enrolment", acct.id, None, at, client)
            return SignInResult(SignIn.NEEDS_ENROLMENT, acct.id)
        if code is None:
            _log(session, "needs_code", acct.id, None, at, client)
            return SignInResult(SignIn.NEEDS_CODE, acct.id)
        if code.strip().isdigit():
            step = secrets.match_totp(
                _open_totp(auth.user_account_id, auth.secret),
                code.strip(),
                at=at.timestamp(),
                after_step=auth.last_used_step if auth.last_used_step is not None else -1,
            )
            if step is None:
                _record_failure(session, acct, at, client, "denied_code")
                return SignInResult(SignIn.DENIED)
            session.execute(
                text("UPDATE identity.authenticator SET last_used_step = :s WHERE id = :i"),
                {"s": step, "i": auth.id},
            )
        elif _use_recovery_code(session, acct.id, code, at):
            _log(session, "recovery_code_used", acct.id, None, at, client)
        else:
            _record_failure(session, acct, at, client, "denied_code")
            return SignInResult(SignIn.DENIED)

    rehash = secrets.needs_rehash(acct.password_hash)
    session.execute(
        text(
            "UPDATE identity.user_account SET last_sign_in_at = :t, failed_attempts = 0, "
            "last_failed_at = NULL, locked_until = NULL, "
            "password_hash = coalesce(:h, password_hash) WHERE id = :a"
        ),
        {"t": at, "a": acct.id, "h": secrets.hash_password(password) if rehash else None},
    )
    if rehash:
        _log(session, "password_rehashed", acct.id, None, at, client)
    token, session_id = _open_session(session, acct.id, at, session_ttl, client, kind=kind)
    return SignInResult(SignIn.OK, acct.id, token, session_id)


# Two-factor enrolment and recovery codes (decision 0063) -------------------------------------

RECOVERY_CODES = 10
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
_RECOVERY_COST = 100_000  # each code carries 60 random bits; PBKDF2 slows offline guessing
ENROLMENT_WINDOW = timedelta(minutes=10)


def _normal_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def new_recovery_code() -> str:
    from secrets import choice

    raw = "".join(choice(_RECOVERY_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def issue_recovery_codes(
    session: Session, account: uuid.UUID, *, client: Client | None = None, cost: int | None = None
) -> list[str]:
    """Retire any unused codes and issue a fresh set, returned once. Run as upp_auth."""
    session.execute(
        text(
            "UPDATE identity.recovery_code SET retired_at = clock_timestamp() "
            "WHERE user_account_id = :a AND used_at IS NULL AND retired_at IS NULL"
        ),
        {"a": account},
    )
    codes = [new_recovery_code() for _ in range(RECOVERY_CODES)]
    for c in codes:
        session.execute(
            text("INSERT INTO identity.recovery_code (user_account_id, code_hash) VALUES (:a, :h)"),
            {"a": account, "h": secrets.hash_password(_normal_code(c), n=cost or _RECOVERY_COST)},
        )
    _log(session, "recovery_codes_issued", account, None, None, client)
    return codes


def _use_recovery_code(session: Session, account: uuid.UUID, code: str, at: datetime) -> bool:
    norm = _normal_code(code)
    if len(norm) != 12:
        return False
    rows = session.execute(
        text(
            "SELECT id, code_hash FROM identity.recovery_code WHERE user_account_id = :a "
            "AND used_at IS NULL AND retired_at IS NULL FOR UPDATE"
        ),
        {"a": account},
    ).all()
    for r in rows:
        if secrets.verify_password(norm, r.code_hash):
            session.execute(
                text("UPDATE identity.recovery_code SET used_at = :t WHERE id = :i"),
                {"t": at, "i": r.id},
            )
            return True
    return False


def start_enrolment(session: Session, account: uuid.UUID) -> tuple[uuid.UUID, bytes]:
    """The authenticator being set up for an account: the one begun in the last ten minutes,
    or a new one. Run as upp_auth after the password has been checked."""
    row = session.execute(
        text(
            "SELECT id, secret FROM identity.authenticator WHERE user_account_id = :a "
            "AND confirmed_at IS NULL AND retired_at IS NULL "
            "AND created_at > clock_timestamp() - :w ORDER BY created_at DESC LIMIT 1"
        ),
        {"a": account, "w": ENROLMENT_WINDOW},
    ).one_or_none()
    if row is not None:
        return row.id, _open_totp(account, row.secret)
    return enroll_totp(session, account)


def finish_enrolment(
    session: Session,
    account: uuid.UUID,
    authenticator: uuid.UUID,
    code: str,
    *,
    now: datetime | None = None,
    session_ttl: timedelta = SESSION_TTL,
    client: Client | None = None,
) -> tuple[str, list[str]] | None:
    """Confirm the new authenticator with a code from it, retire any older one, issue
    recovery codes and open the session. Returns (token, codes), or None if the code is
    wrong. Run as upp_auth."""
    at = now or datetime.now(ZoneInfo("UTC"))
    acct = session.execute(
        text(
            "SELECT id, failed_attempts, last_failed_at, locked_until FROM identity.user_account "
            "WHERE id = :a FOR UPDATE"
        ),
        {"a": account},
    ).one()
    if acct.locked_until is not None and acct.locked_until > at:
        _log(session, "denied_locked", account, None, at, client)
        return None
    if not _one(session, "SELECT identity.may_sign_in(:a, :t)", a=account, t=at):
        _log(session, "denied_role", account, None, at, client)
        return None
    owned = session.execute(
        text(
            "SELECT 1 FROM identity.authenticator WHERE id = :i AND user_account_id = :a "
            "AND confirmed_at IS NULL AND retired_at IS NULL"
        ),
        {"i": authenticator, "a": account},
    ).one_or_none()
    if owned is None or not confirm_totp(session, authenticator, code.strip(), at=at.timestamp()):
        _record_failure(session, acct, at, client, "denied_code")
        return None
    session.execute(
        text(
            "UPDATE identity.authenticator SET retired_at = clock_timestamp() "
            "WHERE user_account_id = :a AND id <> :i AND retired_at IS NULL"
        ),
        {"a": account, "i": authenticator},
    )
    session.execute(
        text(
            "UPDATE identity.user_account SET last_sign_in_at = :t, failed_attempts = 0, "
            "last_failed_at = NULL, locked_until = NULL WHERE id = :a"
        ),
        {"t": at, "a": account},
    )
    _log(session, "enrolled", account, None, at, client)
    codes = issue_recovery_codes(session, account, client=client)
    return _open_session(session, account, at, session_ttl, client)[0], codes


def verify_current_code(session: Session, account: uuid.UUID, code: str) -> bool:
    """Step-up check before a sensitive change: a fresh code from the person's authenticator.
    Run as upp_auth."""
    auth = session.execute(
        text(
            "SELECT id, user_account_id, secret, last_used_step FROM identity.authenticator "
            "WHERE user_account_id = :a AND confirmed_at IS NOT NULL AND retired_at IS NULL "
            "ORDER BY confirmed_at DESC LIMIT 1 FOR UPDATE"
        ),
        {"a": account},
    ).one_or_none()
    if auth is None or not code.strip().isdigit():
        return False
    step = secrets.match_totp(
        _open_totp(account, auth.secret),
        code.strip(),
        after_step=auth.last_used_step if auth.last_used_step is not None else -1,
    )
    if step is None:
        return False
    session.execute(
        text("UPDATE identity.authenticator SET last_used_step = :s WHERE id = :i"),
        {"s": step, "i": auth.id},
    )
    return True


def reset_second_factor(session: Session, account: uuid.UUID) -> None:
    """A team member resets a person's second factor (a lost phone). Run as upp_app."""
    session.execute(text("SELECT identity.reset_second_factor(:a)"), {"a": account})


def sign_out(session: Session, token: str, *, client: Client | None = None) -> None:
    """End the session the token names. Any role may call it; it touches only that row."""
    account = session.execute(
        text("SELECT id FROM identity.user_account WHERE party_id = governance.actor_party()")
    ).scalar()
    session.execute(text("SELECT identity.end_session(:t)"), {"t": token})
    if account is not None:
        _log(session, "signed_out", account, None, None, client)


def release_lockout(session: Session, account: uuid.UUID) -> bool:
    """A team member releases a locked account in their scope. True if it was locked."""
    return bool(_one(session, "SELECT identity.release_lockout(:a)", a=account))


def reseal_totp_secrets(session: Session) -> int:
    """Re-seal every authenticator secret not under the active data key (key rotation).
    Run as the sign-in role. Returns the number re-sealed."""
    rows = session.execute(
        text("SELECT id, user_account_id, secret FROM identity.authenticator FOR UPDATE")
    ).all()
    n = 0
    for r in rows:
        new = crypto.reseal(bytes(r.secret), bound_to=_totp_binding(r.user_account_id))
        if new is not None:
            session.execute(
                text("UPDATE identity.authenticator SET secret = :s WHERE id = :i"),
                {"s": new, "i": r.id},
            )
            n += 1
    return n
