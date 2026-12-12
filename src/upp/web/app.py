"""The web doors: the team console (/team) and the resident portal (/), one application,
server-rendered, working without JavaScript (decision 0011).

Run locally:  uv run uvicorn upp.web.app:create_app --factory --reload
Demo data:    uv run python -m upp.web.demo   (synthetic Kingsbrook, development only)
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.engine import Engine
from starlette.middleware.base import BaseHTTPMiddleware

from upp.api.app import create_api
from upp.config import check_fips, is_production
from upp.db import make_engine
from upp.identity.service import Client, SignIn, sign_in, sign_out
from upp.ledger import ledger_engine
from upp.locale import catalog
from upp.web import (
    field,
    notify_pages,
    resident,
    resident_amenities,
    resident_digest,
    resident_fairhousing,
    resident_frontdesk,
    resident_reviews,
    security_pages,
    survey_pages,
    team,
    team_access,
    team_ai,
    team_amenities,
    team_api,
    team_assets,
    team_banks,
    team_benchmarks,
    team_calls,
    team_close,
    team_collectibility,
    team_collections,
    team_comms,
    team_copilot,
    team_dashboard,
    team_detail,
    team_digest,
    team_entities,
    team_experience,
    team_fairhousing,
    team_fields,
    team_frontdesk,
    team_help,
    team_homes,
    team_households,
    team_inbox,
    team_intake,
    team_journal,
    team_ledger,
    team_legal,
    team_locale,
    team_maintenance,
    team_market,
    team_orders,
    team_parts,
    team_payables,
    team_payments,
    team_people,
    team_polls,
    team_portfolio,
    team_property_entry,
    team_prospects,
    team_record_edits,
    team_reports,
    team_reviews,
    team_sitemap,
    team_stays,
    team_surveys,
    team_unit_types,
    team_units,
    team_vendors,
    team_walks,
    vendor_door,
    views,
)
from upp.web.confirm import ConfirmFirst
from upp.web.core import (
    COOKIE,
    HERE,
    LANG_COOKIE,
    SignInRequired,
    door,
    form_of,
    go,
    offered_tags,
    page,
    request_language,
    transaction,
    web_secret,
)
from upp.web.security_pages import set_ticket

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "font-src 'self'; media-src 'self' blob:; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if is_production():
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
            )
        return response


def _languages(request: Request) -> list[dict]:
    from upp.locale.preference import offered

    with request.app.state.engine.connect() as c:
        return offered(c)


class Language(BaseHTTPMiddleware):
    """Each request starts in the language chosen on this device or offered by the browser;
    a signed-in person's own recorded choice then governs (decision 0068)."""

    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/static/"):
            return await call_next(request)
        catalog.current.set(request_language(request))
        return await call_next(request)


def client_of(request: Request) -> Client:
    """The caller's address and browser, for the sign-in audit trail only. Behind the load
    balancer (E06) the address comes from its forwarded header, configured there."""
    host = request.client.host if request.client else None
    return Client(ip=host, agent=(request.headers.get("user-agent") or "")[:200] or None)


def create_app(engine: Engine | None = None, ledger: Engine | None = None) -> FastAPI:
    web_secret()  # fail closed at start-up, not on the first form
    check_fips()  # production runs on a FIPS 140-3 module or does not start (decision 0062)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine or make_engine()
    app.state.ledger = ledger or ledger_engine()
    catalog.bind(app.state.engine)
    app.add_middleware(ConfirmFirst)  # inside Language: its page speaks the chosen language
    app.add_middleware(Language)
    app.add_middleware(SecurityHeaders)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # The platform's own API (decision 0069), on the same engines and the same security.
    app.mount("/api/v1", create_api(app.state.engine, app.state.ledger), name="api")

    @app.exception_handler(SignInRequired)
    async def _sign_in_first(request: Request, exc: SignInRequired):
        response = RedirectResponse("/sign-in", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/sign-in")
    def sign_in_page(request: Request):
        return page(request, "sign_in.html", step="password", languages=_languages(request))

    @app.post("/sign-in")
    async def sign_in_submit(request: Request):
        form = await form_of(request)
        login = (form.get("login") or "").strip()
        password = form.get("password") or ""
        code = (form.get("code") or "").strip() or None
        from upp.notify import events

        c = client_of(request)
        with transaction(request.app.state.engine, "upp_auth") as s:
            result = sign_in(s, login, password, code, client=c)
            new_device = result.outcome is SignIn.OK and events.device_is_new(
                s, result.account_id, c.agent
            )
        if result.outcome is SignIn.NEEDS_CODE:
            return page(request, "sign_in.html", step="code", login=login)
        if result.outcome is SignIn.NEEDS_ENROLMENT:
            return set_ticket(go("/sign-in/setup"), result.account_id)
        if result.outcome is not SignIn.OK:
            return page(
                request,
                "sign_in.html",
                step="code" if code else "password",
                login=login,
                problem="denied",
            )
        if new_device:
            events.system(
                request.app.state.engine,
                lambda s: events.signed_in(
                    s, events.sender_of(request), result.account_id, c.agent, c.ip
                ),
                token=result.session_token,
            )
        response = go("/")
        response.set_cookie(
            COOKIE,
            result.session_token,
            httponly=True,
            secure=is_production(),
            samesite="lax",
            path="/",
        )
        return response

    @app.post("/sign-out")
    async def sign_out_submit(request: Request):
        with door(request) as d:
            await form_of(request, d)
            sign_out(d.session, d.token, client=client_of(request))
        response = go("/sign-in", "signed_out")
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.post("/language")
    async def choose_language(request: Request):
        """The language for this device before sign-in. One tap, kept for a year."""
        form = await form_of(request)
        tag = form.get("language", "")
        back = form.get("back") or "/sign-in"
        if not back.startswith("/") or back.startswith("//"):
            back = "/sign-in"
        response = go(back)
        if tag in offered_tags(request.app.state.engine):
            response.set_cookie(
                LANG_COOKIE,
                tag,
                max_age=31536000,
                secure=is_production(),
                samesite="lax",
                path="/",
            )
        return response

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    app.include_router(security_pages.router)
    app.include_router(notify_pages.router)
    app.include_router(team_access.router)
    app.include_router(team_people.router)
    app.include_router(team_banks.router)
    app.include_router(team_api.router)
    app.include_router(team_dashboard.router)
    app.include_router(team_portfolio.router)
    app.include_router(team_entities.router)
    app.include_router(team_property_entry.router)
    app.include_router(team_units.router)
    app.include_router(team_fields.router)
    app.include_router(team_homes.router)
    app.include_router(team_households.router)
    app.include_router(team_stays.router)
    app.include_router(team_prospects.router)
    app.include_router(team_journal.router)
    app.include_router(team_record_edits.router)
    app.include_router(team_assets.router)
    app.include_router(team_vendors.router)
    app.include_router(vendor_door.router)
    app.include_router(team_payables.router)
    app.include_router(team_close.router)
    app.include_router(team_locale.router)
    app.include_router(team_maintenance.router)
    app.include_router(team_parts.router)
    app.include_router(team_orders.router)
    app.include_router(team_sitemap.router)
    app.include_router(team_ledger.router)
    app.include_router(team_reports.router)
    app.include_router(team_walks.router)
    app.include_router(views.router)  # saved views on every register (decision 0078)
    app.include_router(team_legal.router)
    app.include_router(team_collections.router)
    app.include_router(team_collectibility.router)
    app.include_router(team_comms.router)
    app.include_router(team_calls.router)
    app.include_router(team_inbox.router)
    app.include_router(team_payments.router)
    app.include_router(team_market.router)
    app.include_router(team_benchmarks.router)
    app.include_router(team_reviews.router)
    app.include_router(team_frontdesk.router)
    app.include_router(team_help.router)
    app.include_router(team_digest.router)
    app.include_router(team_ai.router)
    app.include_router(team_copilot.router)
    app.include_router(team_experience.router)
    app.include_router(team_intake.router)
    app.include_router(team_unit_types.router)
    app.include_router(team_amenities.router)
    app.include_router(resident_amenities.router)
    app.include_router(resident_reviews.router)
    app.include_router(team_polls.router)
    app.include_router(team_surveys.router)
    app.include_router(survey_pages.router)
    app.include_router(resident_frontdesk.router)
    app.include_router(resident_digest.router)
    app.include_router(team_fairhousing.router)
    app.include_router(resident_fairhousing.router)
    app.include_router(field.router)
    app.include_router(team.router)
    app.include_router(team_detail.router)
    app.include_router(resident.router)
    return app
