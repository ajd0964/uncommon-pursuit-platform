"""Two-step sign-in on every door (decision 0065): setting up an authenticator app at the
first sign-in, recovery codes, and the Security screen where a person sees their recent
sign-ins, issues new recovery codes and signs out everywhere else.

Setting up happens between the password and the first session, so the person carries a
short-lived enrolment ticket instead of a session: the account id and an expiry, signed
with the platform's web secret, in a cookie scoped to /sign-in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid

import segno
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text

from upp.config import is_production
from upp.identity import secrets
from upp.identity.service import (
    ENROLMENT_WINDOW,
    finish_enrolment,
    issue_recovery_codes,
    start_enrolment,
    verify_current_code,
)
from upp.web.core import COOKIE, door, form_of, go, page, transaction, web_secret

router = APIRouter()

ENROL_COOKIE = "upp_enrol"


def enrolment_ticket(account: uuid.UUID, *, now: float | None = None) -> str:
    expires = int((now or time.time()) + ENROLMENT_WINDOW.total_seconds())
    body = f"{account}.{expires}"
    mac = hmac.new(web_secret(), b"enrol:" + body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def ticket_account(ticket: str | None, *, now: float | None = None) -> uuid.UUID | None:
    """The account a valid, unexpired ticket names, or None."""
    try:
        account, expires, mac = (ticket or "").split(".")
        want = hmac.new(
            web_secret(), f"enrol:{account}.{expires}".encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(mac, want) or int(expires) < (now or time.time()):
            return None
        return uuid.UUID(account)
    except ValueError:
        return None


def set_ticket(response: Response, account: uuid.UUID) -> Response:
    response.set_cookie(
        ENROL_COOKIE,
        enrolment_ticket(account),
        max_age=int(ENROLMENT_WINDOW.total_seconds()),
        httponly=True,
        secure=is_production(),
        samesite="lax",
        path="/sign-in",
    )
    return response


def _grouped(secret: bytes) -> str:
    key = base64.b32encode(secret).decode().rstrip("=")
    return " ".join(key[i : i + 4] for i in range(0, len(key), 4))


def _setup_page(request: Request, account: uuid.UUID, problem: str | None = None):
    with transaction(request.app.state.engine, "upp_auth") as s:
        auth_id, secret = start_enrolment(s, account)
        login = s.execute(
            text("SELECT login FROM identity.user_account WHERE id = :a"), {"a": account}
        ).scalar_one()
    uri = secrets.provisioning_uri(secret, login)
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=2, dark="#2A0F47")
    return page(
        request,
        "sign_in_setup.html",
        qr=qr,
        key=_grouped(secret),
        authenticator=auth_id,
        problem=problem,
    )


@router.get("/sign-in/setup")
def setup(request: Request):
    account = ticket_account(request.cookies.get(ENROL_COOKIE))
    if account is None:
        return go("/sign-in", "setup_expired")
    return _setup_page(request, account)


@router.post("/sign-in/setup")
async def setup_submit(request: Request):
    from upp.web.app import client_of

    form = await form_of(request)
    account = ticket_account(request.cookies.get(ENROL_COOKIE))
    if account is None:
        return go("/sign-in", "setup_expired")
    try:
        authenticator = uuid.UUID(form.get("authenticator", ""))
    except ValueError as exc:
        raise HTTPException(400) from exc
    code = (form.get("code") or "").strip()
    with transaction(request.app.state.engine, "upp_auth") as s:
        done = finish_enrolment(s, account, authenticator, code, client=client_of(request))
    if done is None:
        return _setup_page(request, account, problem="code")
    token, codes = done
    response = page(request, "sign_in_codes.html", codes=codes, next_url="/")
    response.set_cookie(
        COOKIE, token, httponly=True, secure=is_production(), samesite="lax", path="/"
    )
    response.delete_cookie(ENROL_COOKIE, path="/sign-in")
    return response


# The Security screen -------------------------------------------------------------------------

EVENT_WORDS = {
    "signed_in": "Signed in",
    "signed_out": "Signed out",
    "denied_password": "Wrong password",
    "denied_code": "Wrong code",
    "denied_role": "Sign-in refused: no current access",
    "denied_locked": "Refused while locked",
    "locked": "Locked after failed attempts",
    "lock_released": "Lock released by the office",
    "needs_enrolment": "Asked to set up the second step",
    "session_capped": "Older sessions ended",
    "password_changed": "Password changed",
    "enrolled": "Second step set up",
    "recovery_code_used": "Signed in with a recovery code",
    "recovery_codes_issued": "New recovery codes issued",
    "second_factor_reset": "Second step reset by the office",
    "api_denied": "API key refused",
    "passkey_added": "Passkey added",
    "passkey_removed": "Passkey removed",
    "denied_passkey": "Passkey refused",
    "signed_in_passkey": "Signed in with a passkey",
}


def _browser(agent: str | None) -> str:
    a = (agent or "").lower()
    for key, name in (
        ("edg/", "Edge"),
        ("chrome/", "Chrome"),
        ("firefox/", "Firefox"),
        ("safari/", "Safari"),
    ):
        if key in a:
            return name
    return "Another app" if a else ""


def _security_page(request: Request, d, problem: str | None = None):
    factor = d.row("SELECT * FROM identity.my_second_factor()")
    passkeys = d.rows("SELECT * FROM identity.my_passkeys()")
    events = [
        {
            **dict(e),
            "words": EVENT_WORDS.get(e["kind"], e["kind"]),
            "browser": _browser(e["user_agent"]),
        }
        for e in d.rows("SELECT * FROM identity.my_sign_ins(20)")
    ]
    return page(
        request,
        "security.html",
        d,
        factor=factor,
        passkeys=passkeys,
        events=events,
        back="/team" if d.is_team else "/account",
        problem=problem,
    )


@router.get("/security")
def security(request: Request):
    with door(request) as d:
        return _security_page(request, d)


@router.post("/security/codes")
async def new_codes(request: Request):
    from upp.web.app import client_of

    with door(request) as d:
        await form_of(request, d)
        form = dict(await request.form())
        account = d.value(
            "SELECT id FROM identity.user_account WHERE party_id = governance.actor_party()"
        )
        with transaction(request.app.state.engine, "upp_auth") as s:
            ok = verify_current_code(s, account, form.get("code") or "")
            codes = issue_recovery_codes(s, account, client=client_of(request)) if ok else None
        if codes is None:
            return _security_page(request, d, problem="code")
        return page(request, "sign_in_codes.html", d, codes=codes, next_url="/security")


@router.post("/security/sessions")
async def end_other_sessions(request: Request):
    with door(request) as d:
        await form_of(request, d)
        d.value("SELECT identity.end_my_other_sessions()")
    return go("/security", "sessions_ended")


# Passkeys (decision 0064) --------------------------------------------------------------------


def _origin(request: Request) -> str:
    return f"{request.url.scheme}://{request.url.netloc}"


def _json(body: str | dict, status: int = 200) -> Response:
    import json

    return Response(
        body if isinstance(body, str) else json.dumps(body),
        status_code=status,
        media_type="application/json",
    )


@router.post("/sign-in/passkey/options")
def passkey_options(request: Request):
    from upp.identity.passkeys import relying_party, sign_in_options
    from upp.web.core import same_origin

    if not same_origin(request):
        raise HTTPException(403)
    rp_id, _ = relying_party(_origin(request))
    with transaction(request.app.state.engine, "upp_auth") as s:
        return _json(sign_in_options(s, rp_id))


@router.post("/sign-in/passkey")
async def passkey_sign_in_submit(request: Request):
    from upp.identity.passkeys import passkey_sign_in, relying_party
    from upp.identity.service import SignIn
    from upp.web.app import client_of
    from upp.web.core import same_origin

    if not same_origin(request):
        raise HTTPException(403)
    rp_id, origin = relying_party(_origin(request))
    credential = (await request.body()).decode("utf-8", "replace")
    with transaction(request.app.state.engine, "upp_auth") as s:
        result = passkey_sign_in(s, credential, rp_id, origin, client=client_of(request))
    if result.outcome is not SignIn.OK:
        return _json(
            {
                "ok": False,
                "message": "That passkey didn't work. Try again, or sign in with your password.",
            },
            401,
        )
    response = _json({"ok": True, "next": "/"})
    response.set_cookie(
        COOKIE,
        result.session_token,
        httponly=True,
        secure=is_production(),
        samesite="lax",
        path="/",
    )
    return response


def _my_account(d) -> uuid.UUID:
    return d.value("SELECT id FROM identity.user_account WHERE party_id = governance.actor_party()")


def _csrf_header(request: Request, d) -> None:
    from upp.web.core import same_origin

    if not same_origin(request) or not hmac.compare_digest(
        request.headers.get("x-csrf", ""), d.csrf
    ):
        raise HTTPException(403, "This page expired. Please go back and try again.")


@router.post("/security/passkeys/options")
async def passkey_register_options(request: Request):
    from upp.identity.passkeys import registration_options, relying_party

    with door(request) as d:
        _csrf_header(request, d)
        account = _my_account(d)
    rp_id, _ = relying_party(_origin(request))
    with transaction(request.app.state.engine, "upp_auth") as s:
        return _json(registration_options(s, account, rp_id))


@router.post("/security/passkeys")
async def passkey_register(request: Request):
    import json

    from upp.identity.passkeys import PasskeyRefused, finish_registration, relying_party
    from upp.web.app import client_of

    with door(request) as d:
        _csrf_header(request, d)
        account = _my_account(d)
    try:
        body = json.loads(await request.body())
        credential, name, code = body["credential"], body.get("name", ""), body.get("code", "")
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(400) from exc
    rp_id, origin = relying_party(_origin(request))
    with transaction(request.app.state.engine, "upp_auth") as s:
        if not verify_current_code(s, account, str(code)):
            return _json(
                {
                    "ok": False,
                    "message": "That six-digit code didn't match. Enter the one showing now.",
                },
                400,
            )
        try:
            finish_registration(
                s,
                account,
                json.dumps(credential),
                name,
                rp_id,
                origin,
                client=client_of(request),
            )
        except PasskeyRefused as exc:
            return _json({"ok": False, "message": str(exc)}, 400)
    return _json({"ok": True, "next": "/security?done=passkey_added"})


@router.post("/security/passkeys/{passkey_id}/remove")
async def passkey_remove(request: Request, passkey_id: uuid.UUID):
    with door(request) as d:
        await form_of(request, d)
        d.value("SELECT identity.retire_my_passkey(:k)", k=passkey_id)
    return go("/security", "passkey_removed")
