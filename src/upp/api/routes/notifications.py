"""Notifications (catalog feature comms.notifications; decision 0078): the caller's own
inbox, its states, their delivery settings and push devices, and for a team member with
View on the feature, the delivery log at their properties.

The same functions serve the bell and the Notifications pages, so an app and the console
always agree on what is unread."""

from __future__ import annotations

import uuid
from datetime import datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from upp.api.door import Problem, api_door, invalid, not_found, op
from upp.api.pages import DEFAULT_LIMIT, MAX_LIMIT, Page
from upp.notify import service as ns
from upp.notify import webpush
from upp.notify.catalog import CATEGORIES, CHANNELS, LOCKED, SWITCHABLE

router = APIRouter(tags=["Notifications"])

F = "comms.notifications"
Show = Literal["unread", "all", "saved", "done"]
State = Literal["read", "done", "saved"]


class NotificationOut(BaseModel):
    id: uuid.UUID
    kind: str
    category: str
    priority: str
    title: str
    body: str
    href: str | None
    property_id: uuid.UUID | None
    property_name: str | None
    subject_kind: str | None
    subject_id: uuid.UUID | None
    language: str
    created_at: datetime
    read_at: datetime | None
    done_at: datetime | None
    saved_at: datetime | None
    carried: str | None = Field(description="channel:status pairs for outside deliveries")


def _out(r: dict) -> dict:
    return NotificationOut(**{k: r.get(k) for k in NotificationOut.model_fields}).model_dump(
        mode="json"
    )


class Counts(BaseModel):
    unread: int
    open: int
    saved: int
    done: int


@op(
    router.get,
    "/notifications",
    feature=None,
    right="V",
    response_model=Page[NotificationOut],
    summary="Your notifications",
)
def list_notifications(
    request: Request,
    show: Show = "unread",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
):
    with api_door(request) as d:
        rows = ns.inbox(d.session, d.party_id, show=show, limit=limit)
        return {"data": [_out(r) for r in rows], "next_cursor": None}


@op(
    router.get,
    "/notifications/counts",
    feature=None,
    right="V",
    response_model=Counts,
    summary="How many are unread, open, saved and done",
)
def notification_counts(request: Request):
    with api_door(request) as d:
        return ns.counts(d.session, d.party_id)


class Mark(BaseModel):
    state: State
    on: bool = Field(True, description="False undoes the state")


@op(
    router.post,
    "/notifications/{notification_id}/mark",
    feature=None,
    right="V",
    response_model=NotificationOut,
    summary="Mark one of yours read, done or saved",
)
def mark_notification(request: Request, notification_id: uuid.UUID, body: Mark):
    with api_door(request) as d:
        if not ns.mark(d.session, d.party_id, notification_id, body.state, body.on):
            raise not_found("notification")
        for show in ("all", "done"):
            for r in ns.inbox(d.session, d.party_id, show=show):
                if r["id"] == notification_id:
                    return _out(r)
        raise not_found("notification")


class ReadAll(BaseModel):
    marked: int


@op(
    router.post,
    "/notifications/read-all",
    feature=None,
    right="V",
    response_model=ReadAll,
    summary="Mark every unread notification read",
)
def read_all(request: Request):
    with api_door(request) as d:
        return {"marked": ns.mark_all_read(d.session, d.party_id)}


# Settings -----------------------------------------------------------------------------------


class ChannelGrid(BaseModel):
    category: str
    name: str
    locked: bool = Field(description="Security and emergency notices cannot be switched off")
    email: bool
    sms: bool
    push: bool


class SettingsOut(BaseModel):
    door: str = Field(description="Whose defaults apply: team, resident or vendor")
    quiet_start: time | None
    quiet_end: time | None
    quiet_days: list[int] = Field(description="0 = Monday through 6 = Sunday")
    summary_hour: int | None = Field(description="Hour to bundle email into one summary")
    paused_until: datetime | None
    categories: list[ChannelGrid]


def _settings(d) -> dict:
    which = ns.door_kind(d.session, d.party_id, bool(d.team_properties))
    st = ns.setting(d.session, d.party_id)
    grid = ns.effective_grid(d.session, d.party_id, which)
    cats = []
    for key, name, _ in CATEGORIES:
        cats.append(
            ChannelGrid(
                category=key,
                name=name,
                locked=False,
                **{ch: grid[(key, ch)] for ch in CHANNELS},
            )
        )
    for key, name, _ in LOCKED:
        cats.append(
            ChannelGrid(category=key, name=name, locked=True, **{ch: True for ch in CHANNELS})
        )
    return SettingsOut(
        door=which,
        quiet_start=st["quiet_start"],
        quiet_end=st["quiet_end"],
        quiet_days=list(st["quiet_days"] or []),
        summary_hour=st["summary_hour"],
        paused_until=st["paused_until"],
        categories=cats,
    ).model_dump(mode="json")


@op(
    router.get,
    "/notifications/settings",
    feature=None,
    right="V",
    response_model=SettingsOut,
    summary="Your delivery settings",
)
def get_settings(request: Request):
    with api_door(request) as d:
        return _settings(d)


class ChannelChoice(BaseModel):
    category: str
    channel: Literal["email", "sms", "push"]
    allowed: bool


class SettingsIn(BaseModel):
    quiet_start: time | None = None
    quiet_end: time | None = None
    quiet_days: list[int] | None = None
    summary_hour: int | None = Field(None, ge=0, le=23)
    paused_until: datetime | None = None
    choices: list[ChannelChoice] = Field(default_factory=list)


@op(
    router.put,
    "/notifications/settings",
    feature=None,
    right="V",
    response_model=SettingsOut,
    summary="Change your delivery settings",
)
def put_settings(request: Request, body: SettingsIn):
    with api_door(request) as d:
        try:
            for c in body.choices:
                if c.category not in SWITCHABLE:
                    raise invalid("Security and emergency notices stay on.", field="choices")
                ns.set_preference(d.session, d.party_id, c.category, c.channel, c.allowed)
            ns.save_setting(
                d.session,
                d.party_id,
                quiet_start=body.quiet_start.strftime("%H:%M") if body.quiet_start else None,
                quiet_end=body.quiet_end.strftime("%H:%M") if body.quiet_end else None,
                quiet_days=body.quiet_days,
                summary_hour=body.summary_hour,
                paused_until=body.paused_until,
            )
        except ns.NotifyRefused as why:
            raise invalid(str(why)) from None
        return _settings(d)


# Push devices -------------------------------------------------------------------------------


class PushKey(BaseModel):
    configured: bool
    key: str | None = Field(description="The VAPID public key, base64url, for subscribe()")


@op(
    router.get,
    "/notifications/push/key",
    feature=None,
    right="V",
    response_model=PushKey,
    summary="The server's web push key",
)
def push_key(request: Request):
    with api_door(request):
        return {"configured": webpush.configured(), "key": webpush.public_key_b64u()}


class Subscription(BaseModel):
    endpoint: str = Field(description="The browser's https push endpoint (RFC 8030)")
    p256dh: str
    auth: str


class DeviceOut(BaseModel):
    id: uuid.UUID
    user_agent: str | None
    created_at: datetime
    last_used_at: datetime | None


@op(
    router.get,
    "/notifications/push/devices",
    feature=None,
    right="V",
    response_model=list[DeviceOut],
    summary="Devices that receive your push notifications",
)
def devices(request: Request):
    with api_door(request) as d:
        return webpush.devices(d.session, d.party_id)


@op(
    router.post,
    "/notifications/push/devices",
    feature=None,
    right="V",
    status_code=201,
    response_model=DeviceOut,
    summary="Register this device for push",
)
def subscribe_device(request: Request, body: Subscription):
    with api_door(request) as d:
        try:
            sid = webpush.subscribe(
                d.session,
                d.party_id,
                endpoint=body.endpoint,
                p256dh=body.p256dh,
                auth=body.auth,
                user_agent=request.headers.get("user-agent"),
            )
        except ValueError as why:
            raise invalid(str(why)) from None
        for dev in webpush.devices(d.session, d.party_id):
            if sid is None or dev["id"] == sid:
                return dev
        raise Problem(409, "conflict", "Already registered", "That endpoint belongs elsewhere.")


@op(
    router.delete,
    "/notifications/push/devices/{subscription_id}",
    feature=None,
    right="V",
    status_code=204,
    summary="Stop push to a device",
)
def remove_device(request: Request, subscription_id: uuid.UUID):
    with api_door(request) as d:
        if not webpush.unsubscribe(d.session, d.party_id, subscription_id):
            raise not_found("device")
    from fastapi import Response

    return Response(status_code=204)


# The team's log -----------------------------------------------------------------------------


class LogRow(BaseModel):
    id: uuid.UUID
    kind: str
    category: str
    priority: str
    title: str
    person: str
    property_name: str | None
    language: str
    created_at: datetime
    read_at: datetime | None
    carried: str | None


@op(
    router.get,
    "/notifications/log",
    feature=F,
    right="V",
    response_model=Page[LogRow],
    summary="What people at your properties were told, and how",
)
def delivery_log(
    request: Request,
    property_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
):
    with api_door(request) as d:
        props = d.all_properties
        if property_id is not None:
            if property_id not in props:
                raise not_found("property")
            props = [property_id]
        rows = ns.log(d.session, props, limit=limit)
        return {"data": [LogRow(**r).model_dump(mode="json") for r in rows], "next_cursor": None}
