"""Home site walks in the console (decision 0023): the office's side of a walk. Notes sent
to the office arrive here with their photo, newest first, beside the walks of the last 90
days and what each found. Requests made on a walk are in Service with their clocks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request

from upp.web.core import page
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team/walks")

WALKS_SQL = """
SELECT w.id, w.route, w.started_at, w.completed_at, w.property_id, e.shortcode,
       concat_ws(' ', p.given_name, p.family_name) AS walker,
       (SELECT count(*) FROM service.walk_site s WHERE s.walk_id = w.id) AS sites,
       (SELECT count(*) FROM (SELECT DISTINCT ON (space_id, check_id) outcome
          FROM service.walk_mark m WHERE m.walk_id = w.id
         ORDER BY space_id, check_id, marked_at DESC, id DESC) x WHERE outcome = 'note') AS notes,
       (SELECT count(*) FROM service.walk_mark m WHERE m.walk_id = w.id
          AND m.follow_up = 'request') AS requests
  FROM service.walk w
  JOIN entity.entity e ON e.id = w.property_id
  LEFT JOIN identity.party p ON p.id = w.started_by
 WHERE w.property_id = ANY(:p) AND w.started_at >= :since
 ORDER BY w.started_at DESC
"""

OFFICE_SQL = """
SELECT m.id, m.words, m.marked_at, m.walk_id, w.route, sp.code AS site, c.label, e.shortcode,
       concat_ws(' ', p.given_name, p.family_name) AS by_name
  FROM service.walk_mark m
  JOIN service.walk w ON w.id = m.walk_id
  JOIN service.walk_check c ON c.id = m.check_id
  JOIN inventory.space sp ON sp.id = m.space_id
  JOIN entity.entity e ON e.id = w.property_id
  LEFT JOIN identity.party p ON p.id = m.by_party
 WHERE w.property_id = ANY(:p) AND m.follow_up = 'office' AND m.marked_at >= :since
 ORDER BY m.marked_at DESC
"""


@router.get("")
def walks(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "walks")
        since = datetime.now(UTC) - timedelta(days=90)
        rows = d.rows(WALKS_SQL, p=d.team_properties, since=since)
        office = d.rows(OFFICE_SQL, p=d.team_properties, since=since)
        prop = ctx["prop"]
        return page(
            request,
            "team/walks.html",
            d,
            **ctx,
            tz=prop["time_zone"] if prop else "UTC",
            walks=rows,
            office=office,
            many_assets=len(d.team_properties) > 1,
        )
