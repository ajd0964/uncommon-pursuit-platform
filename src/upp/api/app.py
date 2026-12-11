"""The platform's own API, version 1 (decision 0069), mounted at /api/v1.

JSON over HTTPS, resource-oriented, described by an OpenAPI 3.1 document at
/api/v1/openapi.json (served to authenticated callers only). Errors are RFC 9457 problems.
Every call is recorded in api.request_log; every response carries X-Request-Id and the
caller's remaining allowance in RateLimit-* headers.

Version 1 changes only by addition (a new field, a new operation, a new optional
parameter). Anything that would break a caller ships as /api/v2 beside v1."""

from __future__ import annotations

import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from upp.api.door import Problem, api_door, op
from upp.api.routes import (
    households,
    me,
    notifications,
    properties,
    service_requests,
    sessions,
    tokens,
)
from upp.web.core import transaction

VERSION = "1.0.0"
PROBLEM = "application/problem+json"

DESCRIPTION = """The Uncommon Pursuit Platform's own API: every feature the screens offer,
for the platform's own doors and apps.

**Authentication.** Send `Authorization: Bearer upp_...`. A personal token is issued in the
team console under Administration > API Access and limited to the rights chosen for it;
an app session comes from `POST /sessions` with a sign-in. A call never carries more than
the holder's roles grant at that moment, and row-level security decides which records
exist for the caller, exactly as at the screens.

**Errors** are RFC 9457 problems (`application/problem+json`) with a stable `type`.
**Limits**: 600 calls a minute per token unless set otherwise; a refused call returns 429
with `Retry-After`. **Writes** accept an `Idempotency-Key` header and apply once per key.
**Lists** are newest first, `limit` up to 200, and continue with `cursor`.
**Money** is a decimal string in US dollars. **Times** are ISO 8601 with offset."""


def problem_response(request: Request, p: Problem) -> JSONResponse:
    rid = request.state.api["request_id"]
    request.state.api["outcome"] = p.code
    return JSONResponse(p.body(rid), status_code=p.status, headers=p.headers, media_type=PROBLEM)


class Record(BaseHTTPMiddleware):
    """Request id, timing, RateLimit headers and the append-only record of the call."""

    async def dispatch(self, request, call_next):
        rid = request.headers.get("x-request-id", "")
        if not (8 <= len(rid) <= 64 and rid.replace("-", "").isalnum()):
            rid = str(uuid.uuid4())
        request.state.api = {"request_id": rid, "outcome": "ok"}
        started = time.monotonic()
        response = await call_next(request)
        st = request.state.api
        response.headers["X-Request-Id"] = rid
        response.headers["Cache-Control"] = "no-store"
        rate = st.get("rate")
        if rate:
            response.headers["RateLimit-Limit"] = str(rate["limit"])
            response.headers["RateLimit-Remaining"] = str(rate["remaining"])
            response.headers["RateLimit-Reset"] = str(rate["reset"])
        route = request.scope.get("route")
        outcome = st["outcome"]
        if response.status_code >= 400 and outcome == "ok":
            outcome = "error"
        try:
            with transaction(request.app.state.engine, "upp_auth") as s:
                s.execute(
                    text(
                        "INSERT INTO api.request_log (request_id, token_id, party_id, method, "
                        "route, path, feature_key, needed, status, outcome, duration_ms, "
                        "client_ip, user_agent, idempotency_key) VALUES (:rid, :tok, :party, "
                        ":m, :route, :path, :f, :n, :status, :outcome, :ms, "
                        "CAST(:ip AS inet), :ua, :ik)"
                    ),
                    {
                        "rid": rid,
                        "tok": st.get("token_id"),
                        "party": st.get("party_id"),
                        "m": request.method,
                        "route": getattr(route, "path", "unmatched"),
                        "path": request.url.path[:300],
                        "f": st.get("feature"),
                        "n": st.get("needed") if st.get("feature") else None,
                        "status": response.status_code,
                        "outcome": outcome,
                        "ms": int((time.monotonic() - started) * 1000),
                        "ip": _ip(request),
                        "ua": (request.headers.get("user-agent") or "")[:200] or None,
                        "ik": st.get("idempotency_key"),
                    },
                )
        except Exception:  # noqa: BLE001 - the record must never turn a done call into an error
            import logging

            logging.getLogger("upp.api").exception("could not record API call %s", rid)
        return response


def _ip(request: Request) -> str | None:
    """The caller's address as the server saw it, or None when it is not an address."""
    import ipaddress

    try:
        return str(ipaddress.ip_address(request.client.host)) if request.client else None
    except ValueError:
        return None


def create_api(engine, ledger) -> FastAPI:
    api = FastAPI(
        title="The Uncommon Pursuit Platform API",
        version=VERSION,
        description=DESCRIPTION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        servers=[{"url": "/api/v1"}],
    )
    api.state.engine = engine
    api.state.ledger = ledger
    api.add_middleware(Record)

    @api.exception_handler(Problem)
    async def _problem(request: Request, exc: Problem):
        return problem_response(request, exc)

    @api.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        errors = [
            {"where": ".".join(str(x) for x in e["loc"]), "message": e["msg"]} for e in exc.errors()
        ]
        return problem_response(
            request,
            Problem(422, "invalid", "The request could not be applied", errors=errors),
        )

    @api.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        codes = {404: "not_found", 405: "method_not_allowed"}
        return problem_response(
            request,
            Problem(
                exc.status_code,
                codes.get(exc.status_code, "error"),
                str(exc.detail) if exc.status_code != 404 else "Not found",
            ),
        )

    for module in (sessions, me, tokens, properties, households, service_requests, notifications):
        api.include_router(module.router)

    @op(api.get, "/openapi.json", feature=None, right="V", include_in_schema=False)
    def openapi_document(request: Request):
        with api_door(request):
            pass
        return JSONResponse(document(api))

    return api


def document(api: FastAPI) -> dict:
    """The OpenAPI document, with the bearer scheme and each operation's required right."""
    doc = api.openapi()
    doc.setdefault("components", {}).setdefault("securitySchemes", {})["bearer"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "A token beginning upp_.",
    }
    for path, ops in doc.get("paths", {}).items():
        for verb, o in ops.items():
            if path == "/sessions" and verb == "post":
                o["security"] = []
                continue
            o["security"] = [{"bearer": []}]
            f, r = o.get("x-upp-feature"), o.get("x-upp-right")
            if f:
                o["description"] = (o.get("description") or "") + f"\n\nRequires **{r}** on `{f}`."
    return doc
