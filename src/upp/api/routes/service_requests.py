"""Service requests (catalog feature service.requests; register F04.01, F04.02): every need
from any channel with its D02 §06 response and resolution clocks, fixed when it is reported.

Writes run through the same service functions as the console and the field app, so a
request opened here starts the same clock, and preventive work resolved here still needs its
checklist (upp.service.actions)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from upp.api.door import Problem, api_door, invalid, not_found, once, op, properties_in_reach
from upp.api.pages import DEFAULT_LIMIT, MAX_LIMIT, Page, after, cursor_of
from upp.service import pm
from upp.service.actions import resolve_request
from upp.service.service import report_issue, respond

router = APIRouter(tags=["Service Requests"])

F = "service.requests"
Status = Literal["open", "responded", "resolved", "closed", "cancelled"]
# What a team member records on a resident's behalf (the console's channels, D16 §03 Rule 2).
Channel = Literal[
    "phone", "in_person", "text", "email", "app", "portal", "voicemail", "letter", "staff_observed"
]


class Clock(BaseModel):
    response_due: datetime | None
    responded_at: datetime | None
    response_late: bool
    resolution_due: datetime | None
    resolved_at: datetime | None
    resolution_late: bool
    standard: str | None = Field(description="The governance standard whose clock applies")


class RequestOut(BaseModel):
    id: uuid.UUID
    property_id: uuid.UUID
    category: str
    category_name: str
    channel: str
    status: str
    summary: str
    their_words: str | None
    household_id: uuid.UUID | None
    party_id: uuid.UUID | None
    space_id: uuid.UUID | None
    assigned_to: uuid.UUID | None
    reported_at: datetime
    clock: Clock


class Event(BaseModel):
    kind: str
    note: str | None
    at: datetime
    by_party: uuid.UUID | None


class RequestDetail(RequestOut):
    events: list[Event]


SQL = """
SELECT i.id, i.property_id, i.category, cat.name AS category_name, i.channel::text AS channel,
       i.status::text AS status, i.summary, i.their_words, i.agreement_id, i.party_id,
       i.space_id, i.assigned_to, i.reported_at, i.response_due, i.responded_at,
       i.resolution_due, i.resolved_at, i.standard_code, c.response_late, c.resolution_late
  FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id
  JOIN service.issue_category cat ON cat.code = i.category
 WHERE i.property_id = ANY(:reach)
"""


def out(r) -> dict:
    return RequestOut(
        id=r["id"],
        property_id=r["property_id"],
        category=r["category"],
        category_name=r["category_name"],
        channel=r["channel"],
        status=r["status"],
        summary=r["summary"],
        their_words=r["their_words"],
        household_id=r["agreement_id"],
        party_id=r["party_id"],
        space_id=r["space_id"],
        assigned_to=r["assigned_to"],
        reported_at=r["reported_at"],
        clock=Clock(
            response_due=r["response_due"],
            responded_at=r["responded_at"],
            response_late=bool(r["response_late"]),
            resolution_due=r["resolution_due"],
            resolved_at=r["resolved_at"],
            resolution_late=bool(r["resolution_late"]),
            standard=r["standard_code"],
        ),
    ).model_dump(mode="json")


def _one(d, issue_id: uuid.UUID) -> dict:
    r = d.row(SQL + " AND i.id = :i", reach=d.all_properties, i=issue_id)
    if r is None:
        raise not_found("service request")
    return dict(r)


def _detail(d, issue_id: uuid.UUID) -> dict:
    events = d.rows(
        "SELECT kind, note, at, by_party FROM service.issue_event WHERE issue_id = :i "
        "ORDER BY at, id",
        i=issue_id,
    )
    return {
        **out(_one(d, issue_id)),
        "events": [Event(**dict(e)).model_dump(mode="json") for e in events],
    }


@op(
    router.get,
    "/service-requests",
    feature=F,
    right="V",
    response_model=Page[RequestOut],
    summary="Service requests at your properties",
)
def list_requests(
    request: Request,
    property_id: uuid.UUID | None = None,
    status: Status | None = None,
    category: str | None = None,
    household_id: uuid.UUID | None = None,
    late: Annotated[bool, Query(description="Only requests past a clock")] = False,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
):
    with api_door(request) as d:
        reach = properties_in_reach(d, property_id)
        rows = d.rows(
            SQL + " AND (CAST(:status AS text) IS NULL OR i.status::text = :status)"
            " AND (CAST(:cat AS text) IS NULL OR i.category = :cat)"
            " AND (CAST(:hh AS uuid) IS NULL OR i.agreement_id = :hh)"
            " AND (NOT :late OR c.response_late OR c.resolution_late)"
            " AND (CAST(:after AS uuid) IS NULL OR i.id < :after) ORDER BY i.id DESC LIMIT :n",
            reach=reach,
            status=status,
            cat=category,
            hh=household_id,
            late=late,
            after=after(cursor),
            n=limit + 1,
        )
        rows, nxt = cursor_of([dict(r) for r in rows], limit)
        return {"data": [out(r) for r in rows], "next_cursor": nxt}


@op(
    router.get,
    "/service-requests/{request_id}",
    feature=F,
    right="V",
    response_model=RequestDetail,
    summary="One service request with its history",
)
def get_request(request: Request, request_id: uuid.UUID):
    with api_door(request) as d:
        return _detail(d, request_id)


class NewRequest(BaseModel):
    property_id: uuid.UUID
    category: str = Field(description="A service.issue_category code, e.g. routine_maintenance")
    channel: Channel = Field(description="How the need reached the team")
    their_words: str = Field(min_length=1, max_length=4000, description="As they said it")
    summary: str | None = Field(None, max_length=120, description="Defaults to the first line")
    household_id: uuid.UUID | None = None
    space_id: uuid.UUID | None = None


def _summary(words: str) -> str:
    first = words.strip().splitlines()[0].strip()
    return first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "..."


@op(
    router.post,
    "/service-requests",
    feature=F,
    right="A",
    status_code=201,
    response_model=RequestDetail,
    summary="Record a service request; its clocks start now",
)
def create_request(request: Request, body: NewRequest):
    with api_door(request) as d:
        reach = properties_in_reach(d, body.property_id)
        if not d.value("SELECT 1 FROM service.issue_category WHERE code = :c", c=body.category):
            raise invalid("Unknown category.", field="category")
        party = None
        if body.household_id is not None:
            hh = d.value(
                "SELECT property_id FROM agreement.agreement WHERE id = :a", a=body.household_id
            )
            if hh not in reach:
                raise invalid("That household is not at this property.", field="household_id")
            party = d.value(
                "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
                "AND role = 'lessee' ORDER BY id LIMIT 1",
                a=body.household_id,
            )
        if (
            body.space_id is not None
            and d.value("SELECT property_id FROM inventory.space WHERE id = :s", s=body.space_id)
            not in reach
        ):
            raise invalid("That space is not at this property.", field="space_id")

        def make() -> dict:
            issue = report_issue(
                d.session,
                property_id=body.property_id,
                category=body.category,
                channel=body.channel,
                summary=(body.summary or "").strip() or _summary(body.their_words),
                their_words=body.their_words.strip(),
                party_id=party,
                space_id=body.space_id,
                agreement_id=body.household_id,
                actor=f"party:{d.party_id}",
            )
            return _detail(d, issue.id)

        return once(d, body.model_dump(mode="json"), 201, make)


class Note(BaseModel):
    note: str = Field(min_length=1, max_length=4000)


def _act(request: Request, request_id: uuid.UUID, body: Note, act: str):
    with api_door(request) as d:
        current = _one(d, request_id)
        if current["status"] not in ("open", "responded"):
            raise Problem(
                409, "conflict", "Already finished", f"This request is {current['status']}."
            )

        def make() -> dict:
            note = body.note.strip()
            if act == "respond":
                respond(d.session, request_id, note=note, by_party=d.party_id)
            else:
                try:
                    resolve_request(d.session, request_id, note=note, by_party=d.party_id)
                except pm.ChecklistOpen as e:
                    raise Problem(
                        409,
                        "checklist_open",
                        "Checklist not finished",
                        "Preventive work is resolved by marking every step of its checklist.",
                        open_steps=e.positions,
                    ) from e
            return _detail(d, request_id)

        return once(d, body.model_dump(mode="json"), 200, make)


@op(
    router.post,
    "/service-requests/{request_id}/respond",
    feature=F,
    right="E",
    response_model=RequestDetail,
    summary="Record the first response",
)
def respond_to_request(request: Request, request_id: uuid.UUID, body: Note):
    return _act(request, request_id, body, "respond")


@op(
    router.post,
    "/service-requests/{request_id}/resolve",
    feature=F,
    right="E",
    response_model=RequestDetail,
    summary="Record the resolution",
)
def resolve_a_request(request: Request, request_id: uuid.UUID, body: Note):
    return _act(request, request_id, body, "resolve")
