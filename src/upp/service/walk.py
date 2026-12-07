"""Home site walks (decision 0023).

A walk goes route by route. A route is a street, meaning a section of the asset's space tree
that holds home sites, or, where no streets are on file, a run of twenty home sites in
site-number order. Its home sites are fixed when the walk starts. Each home site is given
every check on the asset's checklist: OK, or a note with its photo that goes to the office or
becomes a service request with its clock. When every home site has every check, the walk is
complete and dated; a walk left part way resumes where it stopped.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.service.field import MAX_PHOTO, PHOTO_TYPES, add_photo
from upp.service.service import report_issue

# Manufactured housing home sites (FieldOperationsAudit ruling 3); editable per asset.
DEFAULT_CHECKS = (
    "Home exterior",
    "Skirting",
    "Steps and deck",
    "Yard and landscaping",
    "Parking",
    "Utility pedestal",
)
BLOCK = 20


class WalkRefused(ValueError):
    """The mark cannot be recorded as given."""


@dataclass
class Route:
    key: str
    name: str
    section_id: uuid.UUID | None
    sites: list[dict] = field(default_factory=list)


def checklist(session: Session, property_id: uuid.UUID) -> list[dict]:
    """The asset's current checklist, created with the six defaults on first use."""
    rows = _checks(session, property_id)
    if not rows:
        for n, label in enumerate(DEFAULT_CHECKS, start=1):
            session.execute(
                text(
                    "INSERT INTO service.walk_check (property_id, position, label) "
                    "VALUES (:p, :n, :l)"
                ),
                {"p": property_id, "n": n, "l": label},
            )
        rows = _checks(session, property_id)
    return rows


def _checks(session: Session, property_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in session.execute(
            text(
                "SELECT id, position, label FROM service.walk_check WHERE property_id = :p "
                "AND retired_at IS NULL ORDER BY position, label"
            ),
            {"p": property_id},
        ).mappings()
    ]


def walk_checks(session: Session, walk_id: uuid.UUID) -> list[dict]:
    """The checks in force when the walk began."""
    return [
        dict(r)
        for r in session.execute(
            text(
                "SELECT c.id, c.position, c.label FROM service.walk_check c "
                "JOIN service.walk w ON w.property_id = c.property_id WHERE w.id = :w "
                "AND c.created_at <= w.started_at "
                "AND (c.retired_at IS NULL OR c.retired_at > w.started_at) "
                "ORDER BY c.position, c.label"
            ),
            {"w": walk_id},
        ).mappings()
    ]


def routes(session: Session, property_id: uuid.UUID) -> list[Route]:
    """Streets first, in name order, then runs of twenty for home sites on no street."""
    lots = session.execute(
        text(
            "SELECT s.id, s.code, p.id AS section_id, coalesce(p.name, p.code) AS street "
            "FROM inventory.space s LEFT JOIN inventory.space p ON p.id = s.parent_id "
            "AND p.space_type = 'section' AND p.retired_at IS NULL "
            "WHERE s.property_id = :p AND s.space_type = 'lot' AND s.retired_at IS NULL "
            "ORDER BY s.code"
        ),
        {"p": property_id},
    ).mappings()
    streets: dict[uuid.UUID, Route] = {}
    loose: list[dict] = []
    for r in lots:
        site = {"id": r["id"], "code": r["code"]}
        if r["section_id"]:
            route = streets.setdefault(
                r["section_id"],
                Route(f"street:{r['section_id']}", r["street"], r["section_id"]),
            )
            route.sites.append(site)
        else:
            loose.append(site)
    out = sorted(streets.values(), key=lambda x: x.name)
    for i in range(0, len(loose), BLOCK):
        run = loose[i : i + BLOCK]
        first, last = run[0]["code"], run[-1]["code"]
        name = f"Home sites {first} to {last}" if first != last else f"Home site {first}"
        out.append(Route(f"run:{first}", name, None, run))
    return out


def start(
    session: Session,
    property_id: uuid.UUID,
    route: Route,
    *,
    by_party: uuid.UUID | None,
    at: datetime | None = None,
) -> uuid.UUID:
    """Start a walk of the route, or return the walk of it already under way."""
    checklist(session, property_id)
    open_ = session.execute(
        text(
            "SELECT id FROM service.walk WHERE property_id = :p AND route = :r "
            "AND completed_at IS NULL"
        ),
        {"p": property_id, "r": route.name},
    ).scalar()
    if open_:
        return open_
    walk_id = session.execute(
        text(
            "INSERT INTO service.walk (property_id, route, section_id, started_at, started_by) "
            "VALUES (:p, :r, :s, coalesce(:at, clock_timestamp()), :by) RETURNING id"
        ),
        {"p": property_id, "r": route.name, "s": route.section_id, "at": at, "by": by_party},
    ).scalar_one()
    for n, site in enumerate(route.sites, start=1):
        session.execute(
            text("INSERT INTO service.walk_site (walk_id, space_id, position) VALUES (:w, :s, :n)"),
            {"w": walk_id, "s": site["id"], "n": n},
        )
    return walk_id


def marks(session: Session, walk_id: uuid.UUID) -> dict[tuple, dict]:
    """The standing mark of each check at each home site: the latest one."""
    rows = session.execute(
        text(
            "SELECT DISTINCT ON (m.space_id, m.check_id) m.id, m.space_id, m.check_id, "
            "m.outcome, m.words, m.follow_up, m.issue_id, m.marked_at, "
            "m.photo IS NOT NULL AS has_photo FROM service.walk_mark m WHERE m.walk_id = :w "
            "ORDER BY m.space_id, m.check_id, m.marked_at DESC, m.id DESC"
        ),
        {"w": walk_id},
    ).mappings()
    return {(r["space_id"], r["check_id"]): dict(r) for r in rows}


def _complete_if_done(session: Session, walk_id: uuid.UUID, at: datetime | None) -> bool:
    checks = walk_checks(session, walk_id)
    sites = session.execute(
        text("SELECT space_id FROM service.walk_site WHERE walk_id = :w"), {"w": walk_id}
    ).scalars()
    have = marks(session, walk_id)
    if all((s, c["id"]) in have for s in sites for c in checks):
        session.execute(
            text(
                "UPDATE service.walk SET completed_at = greatest(started_at, "
                "coalesce(:at, clock_timestamp())) WHERE id = :w AND completed_at IS NULL"
            ),
            {"w": walk_id, "at": at},
        )
        return True
    return False


def mark_ok(
    session: Session,
    walk_id: uuid.UUID,
    space_id: uuid.UUID,
    check_ids: list[uuid.UUID],
    *,
    by_party: uuid.UUID | None,
    at: datetime | None = None,
) -> bool:
    """Mark the checks OK at one home site. Returns True when this completes the walk."""
    for check_id in check_ids:
        session.execute(
            text(
                "INSERT INTO service.walk_mark (walk_id, space_id, check_id, outcome, "
                "marked_at, by_party) VALUES (:w, :s, :c, 'ok', "
                "coalesce(:at, clock_timestamp()), :by)"
            ),
            {"w": walk_id, "s": space_id, "c": check_id, "at": at, "by": by_party},
        )
    return _complete_if_done(session, walk_id, at)


def mark_note(
    session: Session,
    walk_id: uuid.UUID,
    space_id: uuid.UUID,
    check_id: uuid.UUID,
    *,
    words: str,
    photo: bytes,
    media_type: str,
    follow_up: str,
    agreement_id: uuid.UUID | None,
    by_party: uuid.UUID | None,
    at: datetime | None = None,
) -> tuple[uuid.UUID | None, bool]:
    """Record a note with its photo. A note sent as a request opens a routine maintenance
    request at the home site, its clock fixed at the time of the note and the photo kept as
    its before photo. Returns the request (if any) and whether the walk is now complete."""
    words = words.strip()
    if not words:
        raise WalkRefused("A note needs its words.")
    if follow_up not in ("request", "office"):
        raise WalkRefused("A note goes to the office or becomes a request.")
    if not photo or len(photo) > MAX_PHOTO or media_type not in PHOTO_TYPES:
        raise WalkRefused("A note needs its photo, a JPEG, PNG, WebP or HEIC under 15 MB.")
    w = session.execute(
        text("SELECT property_id FROM service.walk WHERE id = :w"), {"w": walk_id}
    ).one()
    label = session.execute(
        text("SELECT label FROM service.walk_check WHERE id = :c"), {"c": check_id}
    ).scalar_one()
    issue_id = None
    if follow_up == "request":
        issue = report_issue(
            session,
            property_id=w.property_id,
            category="routine_maintenance",
            channel="staff_observed",
            summary=f"{label}: {words}"[:120],
            space_id=space_id,
            agreement_id=agreement_id,
            reported_at=at,
        )
        issue_id = issue.id
        add_photo(
            session,
            issue_id,
            stage="before",
            content=photo,
            media_type=media_type,
            by_party=by_party,
            at=at,
        )
    session.execute(
        text(
            "INSERT INTO service.walk_mark (walk_id, space_id, check_id, outcome, words, "
            "follow_up, issue_id, media_type, photo, marked_at, by_party) VALUES (:w, :s, :c, "
            "'note', :words, :f, :i, :mt, :ph, coalesce(:at, clock_timestamp()), :by)"
        ),
        {
            "w": walk_id,
            "s": space_id,
            "c": check_id,
            "words": words,
            "f": follow_up,
            "i": issue_id,
            "mt": media_type,
            "ph": photo,
            "at": at,
            "by": by_party,
        },
    )
    return issue_id, _complete_if_done(session, walk_id, at)
