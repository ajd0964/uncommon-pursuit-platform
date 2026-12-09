"""The API's door (decision 0063): who is calling, what they may do, how often, and the
record of the call.

Every call runs in up to three short transactions:

1. As the sign-in role (upp_auth): find the bearer token by its digest, refuse it if it is
   unknown, expired or revoked, and count the call against the token's per-minute limit.
2. As the doors' role (upp_app) carrying the token on the API channel: row-level security
   decides which records exist for the caller exactly as it does at the screens, and the
   route's feature right is checked against the intersection of the holder's role grants
   and the token's scopes. The work and its idempotency record commit together.
3. As the sign-in role again: one append-only row in api.request_log (written by the
   middleware in upp.api.app after the response is known, so refusals are recorded too).

Each route names the feature and right it needs once, in its declaration (`op`), and the
door reads it from the matched route; the OpenAPI document shows the same declaration, and
the coverage test reads it to prove every feature is reachable."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from upp.access.store import Held, rights_of
from upp.web.core import Door, transaction

TOKEN_PREFIX = "upp_"
RIGHT_LETTERS = "VAED"


class Problem(Exception):
    """An RFC 9457 problem: a stable machine code, a fixed title and a plain detail."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str = "",
        headers: dict | None = None,
        **extra,
    ):
        self.status, self.code, self.title, self.detail = status, code, title, detail
        self.headers = headers or {}
        self.extra = extra
        super().__init__(f"{status} {code}")

    def body(self, request_id: str) -> dict:
        out = {
            "type": f"urn:upp:problem:{self.code}",
            "title": self.title,
            "status": self.status,
            "request_id": request_id,
        }
        if self.detail:
            out["detail"] = self.detail
        out.update(self.extra)
        return out


def not_found(what: str = "record") -> Problem:
    return Problem(404, "not_found", "Not found", f"No such {what} within your reach.")


def invalid(detail: str, **extra) -> Problem:
    return Problem(422, "invalid", "The request could not be applied", detail, **extra)


# Declaring a route ----------------------------------------------------------------------


def op(method: Callable, path: str, *, feature: str | None, right: str, **kw):
    """Declare an API operation with the catalog feature and right it needs. `right` is
    one or more of V, A, E, D; any one suffices. feature=None marks an operation every
    authenticated caller may use (their own profile, signing out)."""
    extra = kw.pop("openapi_extra", {}) or {}
    # "" rather than None: the OpenAPI document drops None, and every operation must show
    # what it needs.
    extra.update({"x-upp-feature": feature or "", "x-upp-right": right})
    return method(path, openapi_extra=extra, **kw)


def declared(request: Request) -> tuple[str | None, str]:
    route = request.scope.get("route")
    extra = getattr(route, "openapi_extra", None) or {}
    return extra.get("x-upp-feature") or None, extra.get("x-upp-right", "V")


# Tokens and limits ----------------------------------------------------------------------


@dataclass
class TokenInfo:
    id: uuid.UUID
    party_id: uuid.UUID
    kind: str
    name: str
    scopes: dict
    expires_at: datetime
    rate: int


def bearer(request: Request) -> str:
    raw = request.headers.get("authorization", "")
    scheme, _, value = raw.partition(" ")
    if scheme.lower() != "bearer" or not value.strip().startswith(TOKEN_PREFIX):
        raise Problem(
            401,
            "unauthenticated",
            "Sign-in required",
            "Send an API token as 'Authorization: Bearer upp_...'.",
            headers={"WWW-Authenticate": 'Bearer realm="upp"'},
        )
    return value.strip()


def hit(conn, key: str, limit: int) -> dict:
    """Count one call against `key` for the current minute; Problem 429 past the limit."""
    row = conn.execute(
        text(
            "INSERT INTO api.rate_window (key, window_start) VALUES (:k, "
            "date_trunc('minute', clock_timestamp())) ON CONFLICT (key, window_start) "
            "DO UPDATE SET calls = api.rate_window.calls + 1 RETURNING calls, window_start"
        ),
        {"k": key},
    ).one()
    if row.calls == 1:
        conn.execute(
            text(
                "DELETE FROM api.rate_window WHERE key = :k "
                "AND window_start < clock_timestamp() - interval '10 minutes'"
            ),
            {"k": key},
        )
    reset = max(1, 60 - int((datetime.now(UTC) - row.window_start).total_seconds()))
    state = {"limit": limit, "remaining": max(0, limit - row.calls), "reset": reset}
    if row.calls > limit:
        raise Problem(
            429,
            "rate_limited",
            "Too many requests",
            f"This credential may make {limit} calls a minute. Try again in {reset} seconds.",
            headers={"Retry-After": str(reset)},
            rate=state,
        )
    return state


def authenticate(engine, token: str, state: dict) -> TokenInfo:
    """Transaction 1: the token, refused unless live, then counted against its limit."""
    with transaction(engine, "upp_auth") as s:
        row = s.execute(
            text(
                "SELECT t.id, t.party_id, t.kind, t.name, t.scopes, t.expires_at, "
                "t.rate_per_minute, t.last_used_at FROM api.token t "
                "JOIN identity.app_session s ON s.id = t.session_id "
                "WHERE s.token_hash = sha256(convert_to(:t, 'UTF8')) AND s.kind = 'api' "
                "AND s.revoked_at IS NULL AND t.revoked_at IS NULL "
                "AND s.expires_at > clock_timestamp()"
            ),
            {"t": token},
        ).one_or_none()
        if row is None:
            deny = Problem(
                401,
                "unauthenticated",
                "Sign-in required",
                "This token is unknown, expired or revoked.",
                headers={"WWW-Authenticate": 'Bearer realm="upp", error="invalid_token"'},
            )
            state["denied"] = True
            raise deny
        state["token_id"] = row.id
        state["party_id"] = row.party_id
        conn = s.connection()
        try:
            # A refused call is not counted: the window rolls back with the refusal.
            state["rate"] = hit(conn, f"token:{row.id}", row.rate_per_minute)
        except Problem as p:
            state["rate"] = p.extra.get("rate")
            raise
        if row.last_used_at is None or (datetime.now(UTC) - row.last_used_at).total_seconds() > 60:
            conn.execute(
                text("UPDATE api.token SET last_used_at = clock_timestamp() WHERE id = :i"),
                {"i": row.id},
            )
        return TokenInfo(
            row.id,
            row.party_id,
            row.kind,
            row.name,
            row.scopes,
            row.expires_at,
            row.rate_per_minute,
        )


def deny_record(request: Request) -> None:
    """A refused bearer token goes to the sign-in audit trail too (decision 0062), with the
    address and agent but never the token."""
    with transaction(request.app.state.engine, "upp_auth") as s:
        s.execute(
            text("SELECT identity.log_auth_event('api_denied', NULL, NULL, NULL, :ip, :ua, :d)"),
            {
                "ip": request.client.host if request.client else None,
                "ua": request.headers.get("user-agent"),
                "d": f"{request.method} {request.url.path}"[:200],
            },
        )


# Rights ---------------------------------------------------------------------------------


def narrow(held: Held, scopes: dict) -> Held:
    """The rights a call carries: what the holder's roles grant now, limited to what the
    token was issued for. "*" in the scopes stands for every feature."""
    out: dict[str, str] = {}
    for key, rights in held.rights.items():
        allowed = (scopes.get("*") or "") + (scopes.get(key) or "")
        kept = "".join(r for r in rights if r in allowed)
        if kept:
            out[key] = kept
    return Held(out, held.roles)


def clean_scopes(scopes: dict) -> dict:
    """Scopes as stored: feature -> rights in VAED order, View implied by any right."""
    out = {}
    for key, rights in scopes.items():
        letters = {r for r in str(rights).upper() if r in RIGHT_LETTERS}
        if letters:
            letters.add("V")
            out[key] = "".join(r for r in RIGHT_LETTERS if r in letters)
    return out


@dataclass
class ApiDoor(Door):
    """A Door for an API call: the same helpers the screens use, plus the token."""

    token_id: uuid.UUID | None = None
    token_kind: str = ""
    token_name: str = ""
    token_scopes: dict = field(default_factory=dict)
    token_expires: datetime | None = None
    request: Request | None = None

    def can(self, feature: str, right: str = "V") -> bool:
        got = self.held.rights.get(feature, "") if self.held is not None else ""
        return any(r in got for r in right)


@contextmanager
def api_door(request: Request) -> Iterator[ApiDoor]:
    """Transaction 2: the call's work under the caller's own row-level security."""
    state = request.state.api
    feature, right = declared(request)
    state["feature"], state["needed"] = feature, right
    token = bearer(request)
    try:
        info = authenticate(request.app.state.engine, token, state)
    except Problem:
        if state.pop("denied", False):
            deny_record(request)
        raise
    with transaction(request.app.state.engine, "upp_app", token, channel="api") as s:
        me = (
            s.execute(
                text(
                    "SELECT p.id, p.given_name, p.family_name, p.preferred_name, "
                    "governance.team_entities() AS team FROM identity.party p "
                    "WHERE p.id = governance.actor_party()"
                )
            )
            .mappings()
            .one_or_none()
        )
        if me is None:
            raise Problem(
                401,
                "unauthenticated",
                "Sign-in required",
                "The holder of this token no longer has access.",
            )
        team = list(me["team"] or [])
        held = narrow(rights_of(s, is_team=bool(team)), info.scopes)
        d = ApiDoor(
            session=s,
            token=token,
            party_id=me["id"],
            name=" ".join(x for x in (me["given_name"], me["family_name"]) if x),
            given_name=me["preferred_name"] or me["given_name"] or "",
            team_properties=team,
            all_properties=team,
            held=held,
            token_id=info.id,
            token_kind=info.kind,
            token_name=info.name,
            token_scopes=info.scopes,
            token_expires=info.expires_at,
            request=request,
        )
        if feature is not None and not d.can(feature, right):
            words = "/".join(
                {"V": "View", "A": "Add", "E": "Edit", "D": "Delete"}[r] for r in right
            )
            raise Problem(
                403,
                "forbidden",
                "Not permitted",
                f"This needs {words} on {feature}, which this token or your role does not include.",
                feature=feature,
                right=right,
            )
        yield d


def properties_in_reach(d: ApiDoor, property_id: uuid.UUID | None) -> list[uuid.UUID]:
    """The properties a list reads: one the caller names (it must be within reach) or
    every one their team role reaches."""
    if property_id is None:
        return list(d.all_properties)
    if property_id not in d.all_properties:
        raise not_found("property")
    return [property_id]


# Idempotent writes ----------------------------------------------------------------------


def once(d: ApiDoor, body: dict, status: int, make: Callable[[], dict]) -> JSONResponse:
    """Apply a write once per Idempotency-Key. The key's record commits with the write, so
    a retry after a lost response returns the first outcome instead of a second write. The
    same key with a different body is refused."""
    request = d.request
    key = request.headers.get("idempotency-key")
    if not key:
        return JSONResponse(make(), status_code=status)
    if not 8 <= len(key) <= 200:
        raise invalid("Idempotency-Key is 8 to 200 characters.")
    route = request.scope["route"].path
    digest = hashlib.sha256(
        (
            request.method
            + " "
            + request.url.path
            + " "
            + json.dumps(body, sort_keys=True, default=str)
        ).encode()
    ).digest()
    request.state.api["idempotency_key"] = key
    conn = d.session.connection()
    fresh = conn.execute(
        text(
            "INSERT INTO api.idempotency (token_id, key, party_id, method, route, body_digest) "
            "VALUES (:t, :k, :p, :m, :r, :b) ON CONFLICT DO NOTHING RETURNING key"
        ),
        {"t": d.token_id, "k": key, "p": d.party_id, "m": request.method, "r": route, "b": digest},
    ).scalar()
    if fresh is None:
        prior = conn.execute(
            text(
                "SELECT body_digest, status, response FROM api.idempotency "
                "WHERE token_id = :t AND key = :k"
            ),
            {"t": d.token_id, "k": key},
        ).one()
        if bytes(prior.body_digest) != digest:
            raise Problem(
                422,
                "idempotency_conflict",
                "Idempotency-Key reused",
                "This key was used for a different request. Use a new key for a new write.",
            )
        return JSONResponse(
            prior.response, status_code=prior.status, headers={"Idempotent-Replayed": "true"}
        )
    payload = make()
    conn.execute(
        text(
            "UPDATE api.idempotency SET status = :s, response = CAST(:r AS jsonb) "
            "WHERE token_id = :t AND key = :k"
        ),
        {"s": status, "r": json.dumps(payload), "t": d.token_id, "k": key},
    )
    return JSONResponse(payload, status_code=status)
