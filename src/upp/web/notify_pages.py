"""The bell, the inbox and the settings on every door (decision 0079), and the team's
delivery log.

/notifications and /notifications/settings belong to the signed-in person whatever door
they use: the page draws itself inside that door's shell (the console, the resident portal
or the vendor portal). /team/notifications is the team's delivery log for the properties in
scope, guarded by comms.notifications."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.notify import service as ns
from upp.notify import webpush
from upp.notify.catalog import CATEGORIES, CHANNEL_WORDS, CHANNELS, LOCKED
from upp.web.core import FLASHES, Door, door, form_of, go, page

router = APIRouter()

FLASHES.update(
    {
        "notify_saved": ("ok", "Saved. Your notifications will follow these choices."),
        "notify_all_read": ("ok", "Everything is marked read."),
        "notify_run": ("ok", "Everything that was due has gone out."),
        "notify_device_off": ("ok", "That device will no longer receive push."),
    }
)

SHOWS = (("unread", "Unread"), ("all", "All"), ("saved", "Saved"), ("done", "Done"))


def _shell(request: Request, d: Door, nav: str) -> tuple[str, dict]:
    """The door's own frame around a personal page."""
    if d.is_team:
        from upp.access.store import rights_of
        from upp.web.team import _base

        if d.held is None:
            d.held = rights_of(d.session, is_team=True)
        return "team/base.html", _base(d, nav)
    from upp.web.resident import _ctx

    ctx = _ctx(d, "account")
    if ctx["home"] is None:
        vendors = [dict(r) for r in d.rows("SELECT * FROM payables.my_vendors()")]
        if vendors:
            return "vendor/base.html", {"vendors": vendors, "v": vendors[0], "nav": "notify"}
    return "resident/base.html", ctx


def _door_of(d: Door, ctx: dict) -> str:
    if d.is_team:
        return "team"
    return "resident" if ctx.get("home") is not None else "vendor"


@router.get("/notifications")
def inbox(request: Request, show: str = "unread"):
    with door(request) as d:
        base, ctx = _shell(request, d, "notifications")
        if show not in dict(SHOWS):
            show = "unread"
        when = _tz(ctx)
        ctx.pop("tz", None)
        return page(
            request,
            "notifications.html",
            d,
            **ctx,
            base=base,
            show=show,
            shows=SHOWS,
            rows=ns.inbox(d.session, d.party_id, show=show),
            counts=ns.counts(d.session, d.party_id),
            tz=when,
            today=datetime.now(UTC),
        )


def _tz(ctx: dict) -> str | None:
    prop = ctx.get("prop")
    if prop and prop.get("time_zone"):
        return prop["time_zone"]
    return ctx.get("tz")


@router.get("/notifications/open/{notification_id}")
def open_one(request: Request, notification_id: uuid.UUID):
    """Reading a notification marks it read and opens what it is about."""
    with door(request) as d:
        row = d.row(
            "SELECT href FROM notify.notification WHERE id = :i AND party_id = :p",
            i=notification_id,
            p=d.party_id,
        )
        if row is None:
            raise HTTPException(404)
        ns.mark(d.session, d.party_id, notification_id, "read")
        target = row["href"] or "/notifications"
    return go(target)


@router.post("/notifications/read-all")
async def read_all(request: Request):
    with door(request) as d:
        await form_of(request, d)
        ns.mark_all_read(d.session, d.party_id)
    return go("/notifications", "notify_all_read")


@router.post("/notifications/{notification_id}/{act}")
async def act(request: Request, notification_id: uuid.UUID, act: str):
    states = {
        "read": ("read", True),
        "done": ("done", True),
        "undo": ("done", False),
        "save": ("saved", True),
        "unsave": ("saved", False),
    }
    if act not in states:
        raise HTTPException(404)
    with door(request) as d:
        form = await form_of(request, d)
        if not ns.mark(d.session, d.party_id, notification_id, *states[act]):
            raise HTTPException(404)
        back = form.get("back") or "/notifications"
        if not back.startswith("/notifications"):
            back = "/notifications"
    return go(back)


# Settings -----------------------------------------------------------------------------------


def _settings_page(request: Request, d: Door, problem: str | None = None, code: int = 200):
    base, ctx = _shell(request, d, "notifications")
    which = _door_of(d, ctx)
    response = page(
        request,
        "notifications_settings.html",
        d,
        **ctx,
        base=base,
        which=which,
        categories=CATEGORIES,
        locked=LOCKED,
        channels=CHANNELS,
        channel_words=CHANNEL_WORDS,
        grid=ns.effective_grid(d.session, d.party_id, which),
        setting=ns.setting(d.session, d.party_id),
        resident_quiet=ns.RESIDENT_QUIET,
        devices=webpush.devices(d.session, d.party_id),
        push_key=webpush.public_key_b64u(),
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/notifications/settings")
def settings(request: Request):
    with door(request) as d:
        return _settings_page(request, d)


@router.post("/notifications/settings")
async def save_settings(request: Request):
    with door(request) as d:
        await form_of(request, d)
        form = await request.form()
        base, ctx = _shell(request, d, "notifications")
        which = _door_of(d, ctx)
        wanted = set()
        for key in form.getlist("on"):
            cat, _, ch = key.partition(":")
            wanted.add((cat, ch))
        quiet_on = form.get("quiet") == "on"
        pause = form.get("pause") or ""
        paused_until = None
        if pause and pause != "off":
            try:
                paused_until = datetime.now(UTC) + timedelta(minutes=int(pause))
            except ValueError:
                paused_until = None
        elif pause == "":
            paused_until = ns.setting(d.session, d.party_id).get("paused_until")
        summary = form.get("summary") or ""
        try:
            ns.save_preferences(d.session, d.party_id, which, wanted)
            ns.save_setting(
                d.session,
                d.party_id,
                quiet_start=form.get("quiet_start") if quiet_on else None,
                quiet_end=form.get("quiet_end") if quiet_on else None,
                quiet_days=[int(x) for x in form.getlist("quiet_day") if x.isdigit()],
                summary_hour=int(summary) if summary.isdigit() else None,
                paused_until=paused_until,
            )
        except ns.NotifyRefused as why:
            return _settings_page(request, d, str(why), 422)
    return go("/notifications/settings", "notify_saved")


# Push devices -------------------------------------------------------------------------------


@router.get("/notifications/push/key")
def push_key(request: Request):
    with door(request):
        key = webpush.public_key_b64u()
    return Response(
        json.dumps({"key": key, "configured": webpush.configured()}),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/notifications/push")
async def push_subscribe(request: Request):
    """The browser posts its PushSubscription (RFC 8030) with the form token in a header."""
    with door(request) as d:
        import hmac

        if not hmac.compare_digest(request.headers.get("x-csrf", ""), d.csrf):
            raise HTTPException(403, "This page expired. Please reload and try again.")
        try:
            body = json.loads((await request.body()) or b"{}")
            keys = body.get("keys") or {}
            sid = webpush.subscribe(
                d.session,
                d.party_id,
                endpoint=str(body.get("endpoint", "")),
                p256dh=str(keys.get("p256dh", "")),
                auth=str(keys.get("auth", "")),
                user_agent=request.headers.get("user-agent"),
            )
        except (ValueError, json.JSONDecodeError) as why:
            raise HTTPException(422, str(why)) from None
    return Response(json.dumps({"ok": True, "id": str(sid) if sid else None}),
                    media_type="application/json")  # fmt: skip


@router.post("/notifications/push/{subscription_id}/remove")
async def push_remove(request: Request, subscription_id: uuid.UUID):
    with door(request) as d:
        await form_of(request, d)
        webpush.unsubscribe(d.session, d.party_id, subscription_id)
    return go("/notifications/settings", "notify_device_off")


SERVICE_WORKER = (Path(__file__).parent / "static" / "notify-sw.js").read_text()


@router.get("/notify-sw.js")
def service_worker():
    return Response(
        SERVICE_WORKER,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


# The team's delivery log --------------------------------------------------------------------


@router.get("/team/notifications")
def team_log(request: Request):
    from upp.web.team import _base, team_door

    with team_door(request) as d:
        ctx = _base(d, "notifications")
        props = d.team_properties
        return page(
            request,
            "team/notifications.html",
            d,
            **ctx,
            rows=ns.log(d.session, props),
            figures=ns.log_counts(d.session, props),
            waiting=d.value(
                "SELECT count(*) FROM notify.delivery d JOIN notify.notification n "
                "ON n.id = d.notification_id WHERE n.property_id = ANY(:p) "
                "AND d.status IN ('held', 'bundled')",
                p=props,
            ),
            push_ready=webpush.configured(),
            tz=ctx["prop"]["time_zone"] if ctx.get("prop") else None,
        )


@router.post("/team/notifications/run")
async def team_run(request: Request):
    from upp.notify.deliver import run_due
    from upp.web.team import team_door
    from upp.web.team_comms import sender

    with team_door(request) as d:
        await form_of(request, d)
        if not d.can("comms.notifications", "E"):
            raise HTTPException(403)
        token = d.token
    run_due(request.app.state.engine, sender(request), token=token)
    return go("/team/notifications", "notify_run")
