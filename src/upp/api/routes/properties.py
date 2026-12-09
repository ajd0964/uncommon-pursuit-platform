"""Properties (catalog feature portfolio.properties; register F01.01, F01.02)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from upp.api.door import api_door, not_found, op
from upp.api.pages import DEFAULT_LIMIT, MAX_LIMIT, Page, after, cursor_of

router = APIRouter(tags=["Properties"])

F = "portfolio.properties"


class Address(BaseModel):
    line1: str
    line2: str | None
    locality: str
    region: str
    postal_code: str
    country: str


class PropertyOut(BaseModel):
    id: uuid.UUID
    shortcode: str
    name: str
    legal_name: str
    asset_class: str
    address: Address
    jurisdiction: str
    time_zone: str
    home_sites: int


SQL = """
SELECT e.id, e.shortcode::text AS shortcode, coalesce(e.display_name, e.legal_name) AS name,
       e.legal_name, pp.primary_asset_class::text AS asset_class, pp.address_line1,
       pp.address_line2, pp.locality, pp.region, pp.postal_code, pp.country::text AS country,
       pp.jurisdiction, pp.time_zone,
       (SELECT count(*) FROM inventory.space s WHERE s.property_id = e.id
         AND s.space_type = 'lot' AND s.retired_at IS NULL) AS home_sites
  FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id
 WHERE e.id = ANY(:reach)
"""


def out(r) -> dict:
    return PropertyOut(
        id=r["id"],
        shortcode=r["shortcode"],
        name=r["name"],
        legal_name=r["legal_name"],
        asset_class=r["asset_class"],
        address=Address(
            line1=r["address_line1"],
            line2=r["address_line2"],
            locality=r["locality"],
            region=r["region"],
            postal_code=r["postal_code"],
            country=r["country"],
        ),
        jurisdiction=r["jurisdiction"],
        time_zone=r["time_zone"],
        home_sites=r["home_sites"],
    ).model_dump(mode="json")


@op(
    router.get,
    "/properties",
    feature=F,
    right="V",
    response_model=Page[PropertyOut],
    summary="Properties within your reach",
)
def list_properties(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
):
    with api_door(request) as d:
        rows = d.rows(
            SQL + " AND (CAST(:after AS uuid) IS NULL OR e.id < :after) "
            "ORDER BY e.id DESC LIMIT :n",
            reach=d.all_properties,
            after=after(cursor),
            n=limit + 1,
        )
        rows, nxt = cursor_of([dict(r) for r in rows], limit)
        return {"data": [out(r) for r in rows], "next_cursor": nxt}


@op(
    router.get,
    "/properties/{property_id}",
    feature=F,
    right="V",
    response_model=PropertyOut,
    summary="One property",
)
def get_property(request: Request, property_id: uuid.UUID):
    with api_door(request) as d:
        r = d.row(SQL + " AND e.id = :id", reach=d.all_properties, id=property_id)
        if r is None:
            raise not_found("property")
        return out(r)
