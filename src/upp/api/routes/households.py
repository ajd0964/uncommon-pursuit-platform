"""Households: a lease and the people on it (catalog feature residents.households; register
F02.01). The same query the Residents screen reads, so the API and the screen never
disagree about who lives where or what they owe."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from upp.api.door import api_door, not_found, op, properties_in_reach
from upp.api.pages import DEFAULT_LIMIT, MAX_LIMIT, Page, after, cursor_of
from upp.web.team import RESIDENTS_SQL

router = APIRouter(tags=["Households"])

F = "residents.households"
Status = Literal["draft", "pending_signature", "active", "notice_given", "ended"]


class SiteRef(BaseModel):
    id: uuid.UUID
    code: str


class HouseholdOut(BaseModel):
    id: uuid.UUID
    reference: str
    status: str
    property_id: uuid.UUID
    site: SiteRef | None
    names: str
    balance: Decimal
    open_requests: int
    legal_stage: str | None
    activated_at: datetime | None


class Person(BaseModel):
    party_id: uuid.UUID
    name: str
    role: str


class HouseholdDetail(HouseholdOut):
    people: list[Person]


def out(r) -> dict:
    return HouseholdOut(
        id=r["id"],
        reference=r["reference"],
        status=r["status"],
        property_id=r["property_id"],
        site=SiteRef(id=r["site_id"], code=r["site"]) if r["site_id"] else None,
        names=r["names"],
        balance=r["balance"],
        open_requests=r["open_requests"],
        legal_stage=r["legal_stage"],
        activated_at=r["activated_at"],
    ).model_dump(mode="json")


@op(
    router.get,
    "/households",
    feature=F,
    right="V",
    response_model=Page[HouseholdOut],
    summary="Households at your properties",
)
def list_households(
    request: Request,
    property_id: uuid.UUID | None = None,
    status: Status | None = None,
    owing: Annotated[bool, Query(description="Only households with a balance due")] = False,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
):
    with api_door(request) as d:
        reach = properties_in_reach(d, property_id)
        rows = d.rows(
            RESIDENTS_SQL + " AND (CAST(:status AS text) IS NULL OR a.status::text = :status)"
            " AND (NOT :owing OR coalesce(b.balance, 0) > 0)"
            " AND (CAST(:after AS uuid) IS NULL OR a.id < :after) ORDER BY a.id DESC LIMIT :n",
            props=reach,
            status=status,
            owing=owing,
            after=after(cursor),
            n=limit + 1,
        )
        rows, nxt = cursor_of([dict(r) for r in rows], limit)
        return {"data": [out(r) for r in rows], "next_cursor": nxt}


@op(
    router.get,
    "/households/{household_id}",
    feature=F,
    right="V",
    response_model=HouseholdDetail,
    summary="One household and the people on its lease",
)
def get_household(request: Request, household_id: uuid.UUID):
    with api_door(request) as d:
        r = d.row(RESIDENTS_SQL + " AND a.id = :a", props=d.all_properties, a=household_id)
        if r is None:
            raise not_found("household")
        people = d.rows(
            "SELECT ap.party_id, ap.role::text AS role, "
            "concat_ws(' ', p.given_name, p.family_name) AS name "
            "FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
            "WHERE ap.agreement_id = :a ORDER BY ap.id",
            a=household_id,
        )
        return {**out(r), "people": [dict(p) for p in people]}
