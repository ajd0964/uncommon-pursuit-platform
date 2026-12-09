"""App sessions: how the platform's own apps sign a person in to the API (decision 0069).

A sign-in here is the same sign-in as the screens (password, roles in force, second factor
where required) and opens an API-channel session for eight hours that carries every right
the person's roles grant. Personal tokens with narrower rights are issued in the console.
Sign-in attempts are limited per sign-in name and per address before any password is
checked."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from upp.api.door import Problem, api_door, hit, op
from upp.identity.service import Client, SignIn, sign_in
from upp.web.core import transaction

router = APIRouter(tags=["Sessions"])

SIGN_INS_PER_NAME = 10
SIGN_INS_PER_ADDRESS = 60


class SignInBody(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    code: str | None = Field(None, max_length=12, description="Second-factor code, if required")
    device: str = Field("App", min_length=1, max_length=80, description="Names the session")


class SessionOut(BaseModel):
    token: str = Field(description="Shown once. Send as 'Authorization: Bearer <token>'.")
    token_id: uuid.UUID
    expires_at: datetime


@op(
    router.post,
    "/sessions",
    feature=None,
    right="A",
    status_code=201,
    response_model=SessionOut,
    summary="Sign in and open an app session",
)
def open_session(request: Request, body: SignInBody):
    state = request.state.api
    ip = request.client.host if request.client else "unknown"
    with transaction(request.app.state.engine, "upp_auth") as s:
        conn = s.connection()
        try:
            hit(conn, f"signin-ip:{ip}", SIGN_INS_PER_ADDRESS)
            hit(conn, f"signin:{body.login.strip().lower()}", SIGN_INS_PER_NAME)
        except Problem:
            state["outcome"] = "rate_limited"
            raise
    with transaction(request.app.state.engine, "upp_auth") as s:
        result = sign_in(
            s,
            body.login,
            body.password,
            (body.code or "").strip() or None,
            kind="api",
            client=Client(ip=ip, agent=(request.headers.get("user-agent") or "")[:200] or None),
        )
        if result.outcome is SignIn.NEEDS_CODE:
            raise Problem(
                401,
                "second_factor_required",
                "Second factor required",
                "Send the code from the authenticator app in `code`.",
            )
        if result.outcome is SignIn.NEEDS_ENROLMENT:
            raise Problem(
                403,
                "enrolment_required",
                "Second factor not set up",
                "Set up the authenticator app by signing in once in a browser; it is never "
                "set up over the API.",
            )
        if result.outcome is not SignIn.OK:
            raise Problem(401, "sign_in_denied", "Sign-in denied", "Those details didn't match.")
        row = s.execute(
            text(
                "INSERT INTO api.token (session_id, party_id, kind, name, scopes, hint, "
                "expires_at) SELECT s.id, ua.party_id, 'app', :n, CAST(:sc AS jsonb), :h, "
                "s.expires_at FROM identity.app_session s JOIN identity.user_account ua "
                "ON ua.id = s.user_account_id WHERE s.id = :s RETURNING id, party_id, expires_at"
            ),
            {
                "n": body.device.strip(),
                "sc": '{"*": "VAED"}',
                "h": result.session_token[-4:],
                "s": result.session_id,
            },
        ).one()
        state["token_id"], state["party_id"] = row.id, row.party_id
    return SessionOut(token=result.session_token, token_id=row.id, expires_at=row.expires_at)


@op(
    router.delete,
    "/sessions/current",
    feature=None,
    right="D",
    status_code=204,
    summary="Sign out: revoke the token this call carries",
)
def close_session(request: Request):
    with api_door(request) as d:
        d.value("SELECT api.revoke_token(api.current_token(), 'Signed out')")
    from fastapi import Response

    return Response(status_code=204)
