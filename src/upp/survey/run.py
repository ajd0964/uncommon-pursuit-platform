"""Send every survey owed today, at every property with a live survey (decision 0039).

Run from the server's scheduler once an hour or once a day:
    uv run python -m upp.survey.run
Links point at UPP_PUBLIC_URL. Safe to run as often as wanted; an invitation is recorded
once per person, reason and subject.
"""

from __future__ import annotations

import sys

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import configured
from upp.config import get_secret
from upp.db import make_engine
from upp.survey.service import run_due


def main() -> int:
    base = get_secret("PUBLIC_URL")
    if not base:
        print("UPP_PUBLIC_URL is not set; survey links need it.", file=sys.stderr)
        return 2
    engine = make_engine()
    sender = configured()
    with Session(engine) as s:
        props = s.execute(
            text(
                "SELECT DISTINCT sv.property_id, coalesce(e.display_name, e.legal_name) AS name, "
                "pp.time_zone FROM survey.survey sv JOIN entity.entity e ON e.id = sv.property_id "
                "JOIN inventory.property_profile pp ON pp.entity_id = sv.property_id "
                "WHERE sv.status = 'live'"
            )
        ).all()
        for p in props:
            r = run_due(
                s,
                sender,
                property_id=p.property_id,
                community=p.name,
                time_zone=p.time_zone,
                base_url=base,
            )
            print(
                f"{p.name}: {r.sent} sent, {r.portal_only} in the portal only, {r.waiting} waiting"
            )
            s.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
