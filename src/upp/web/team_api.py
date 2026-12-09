"""API Access (decision 0063): issue, see and revoke the tokens that open the platform's own
API, and read the record of every call made with them.

A token is issued here only, by a signed-in person for themselves. It is shown once and
kept only as a digest. It carries at most what its holder's roles grant at the moment of
each call, narrowed to the rights chosen here, and ends within 90 days, when it is revoked,
or when the holder's access ends, whichever comes first."""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request

from upp.access.catalog import FEATURES
from upp.api.door import TOKEN_PREFIX, clean_scopes
from upp.web.core import form_of, go, page
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team/admin/api")

LONGEST_DAYS = 90
LIFETIMES = (7, 30, 90)
PRESETS = {
    "read": ("View Only", "Reads every feature I can see; changes nothing"),
    "all": ("All Rights", "Everything my roles allow, as they change"),
    "custom": ("Chosen Rights", "Only the rights I tick feature by feature below"),
}


def _tokens(d) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT t.id, t.kind, t.name, t.hint, t.scopes, t.created_at, t.expires_at, "
            "t.last_used_at, t.revoked_at, t.revoked_why, t.party_id, "
            "concat_ws(' ', p.given_name, p.family_name) AS holder, "
            "(t.revoked_at IS NULL AND t.expires_at > now()) AS live "
            "FROM api.token t JOIN identity.party p ON p.id = t.party_id "
            "ORDER BY (t.revoked_at IS NULL AND t.expires_at > now()) DESC, t.created_at DESC "
            "LIMIT 200"
        )
    ]


def _calls(d) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT l.at, l.method, l.route, l.status, l.outcome, l.duration_ms, "
            "l.feature_key, t.name AS token "
            "FROM api.request_log l LEFT JOIN api.token t ON t.id = l.token_id "
            "ORDER BY l.at DESC LIMIT 50"
        )
    ]


def _held(d) -> list:
    return [f for f in FEATURES if d.held.rights.get(f.key)]


def _screen(request: Request, d, **extra):
    return page(
        request,
        "team/api_access.html",
        d,
        **_base(d, "api"),
        tokens=_tokens(d),
        calls=_calls(d),
        held=_held(d),
        presets=PRESETS,
        lifetimes=LIFETIMES,
        **extra,
    )


@router.get("")
def api_access(request: Request):
    with team_door(request) as d:
        return _screen(request, d)


@router.post("")
async def issue(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        name = (form.get("name") or "").strip()
        preset = form.get("preset") or "read"
        try:
            days = int(form.get("days") or 30)
        except ValueError:
            days = 0
        if not name or len(name) > 80 or preset not in PRESETS or not 1 <= days <= LONGEST_DAYS:
            return _screen(request, d, problem="incomplete")
        mine = d.held.rights
        if preset == "all":
            scopes = {"*": "VAED"}
        elif preset == "read":
            scopes = {"*": "V"}
        else:
            chosen: dict[str, str] = {}
            for f in FEATURES:
                letters = "".join(x for x in "VAED" if form.get(f"{x}:{f.key}"))
                letters = "".join(x for x in letters if x in mine.get(f.key, ""))
                if letters:
                    chosen[f.key] = letters
            scopes = clean_scopes(chosen)
            if not scopes:
                return _screen(request, d, problem="no_rights")
        secret = TOKEN_PREFIX + secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(days=days)
        d.value(
            "SELECT api.issue_token(:s, :n, CAST(:sc AS jsonb), :x)",
            s=secret,
            n=name,
            sc=json.dumps(scopes),
            x=expires,
        )
        # Shown once, on this response only; never in a link, a log or a later page.
        return _screen(request, d, secret=secret, issued_name=name)


@router.post("/{token_id}/revoke")
async def revoke(request: Request, token_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        if not d.value("SELECT 1 FROM api.token WHERE id = :i", i=token_id):
            raise HTTPException(404)
        d.value(
            "SELECT api.revoke_token(:i, :w)",
            i=token_id,
            w=(form.get("reason") or "").strip()[:200] or "Revoked at the console",
        )
    return go("/team/admin/api", "token_revoked")
