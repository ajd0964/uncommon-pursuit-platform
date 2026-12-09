"""API access (catalog feature admin.api; register F01.14): the tokens you hold, and for an
administrator everyone's, with revocation. Personal tokens are issued only at the console,
where the person is signed in with their second factor, so no token mints another."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from upp.api.door import api_door, not_found, op

router = APIRouter(tags=["API Access"])

F = "admin.api"


class TokenRow(BaseModel):
    id: uuid.UUID
    party_id: uuid.UUID
    kind: str
    name: str
    hint: str = Field(description="Last four characters of the token")
    scopes: dict[str, str]
    rate_per_minute: int
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


SQL = (
    "SELECT id, party_id, kind, name, hint, scopes, rate_per_minute, created_at, expires_at, "
    "last_used_at, revoked_at FROM api.token"
)


@op(
    router.get,
    "/tokens",
    feature=F,
    right="V",
    response_model=list[TokenRow],
    summary="API tokens you can see",
)
def list_tokens(request: Request):
    with api_door(request) as d:
        return [dict(r) for r in d.rows(SQL + " ORDER BY created_at DESC LIMIT 500")]


class Why(BaseModel):
    reason: str = Field("Revoked", max_length=200)


@op(
    router.post,
    "/tokens/{token_id}/revoke",
    feature=F,
    right="D",
    response_model=TokenRow,
    summary="Revoke a token at once",
)
def revoke(request: Request, token_id: uuid.UUID, body: Why):
    with api_door(request) as d:
        if d.row(SQL + " WHERE id = :i", i=token_id) is None:
            raise not_found("token")
        d.value("SELECT api.revoke_token(:i, :w)", i=token_id, w=body.reason)
        return dict(d.row(SQL + " WHERE id = :i", i=token_id))
