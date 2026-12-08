"""The property's site map (decision 0029): its plat or site plan, with every home site placed
where it really is and coloured by its status. Opens from the asset record. A team member
files the plan (PNG or JPEG) and places each site on it with a tap."""

from __future__ import annotations

import hmac
import uuid
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.web.core import go, page, same_origin
from upp.web.siteplan import PlanRefused, image_facts, sha256
from upp.web.team import _base, team_door
from upp.web.team_detail import SITES_SQL, _prop_or_404, _site_key

router = APIRouter(prefix="/team")

LARGEST = 20 * 1024 * 1024


def status_of(site: dict) -> str:
    if site.get("balance", 0) > 0:
        return "owes"
    return "occupied" if site.get("agreement_id") else "open"


def current_plan(d, property_id) -> dict | None:
    row = d.row(
        "SELECT id, title, width, height, uploaded_at, uploaded_by FROM inventory.site_plan "
        "WHERE property_id = :p AND superseded_at IS NULL",
        p=property_id,
    )
    return dict(row) if row else None


def site_map(d, prop, sites: list[dict] | None = None) -> dict:
    """The current plan, the sites placed on it (with their status) and the sites not yet
    placed. Without a plan, every site is unplaced."""
    if sites is None:
        sites = sorted(
            (dict(r) for r in d.rows(SITES_SQL, props=[prop["id"]])),
            key=lambda r: _site_key(r["code"]),
        )
    plan = current_plan(d, prop["id"])
    placed: dict = {}
    if plan:
        placed = {
            r["space_id"]: r
            for r in d.rows(
                "SELECT space_id, x, y FROM inventory.space_position_current WHERE plan_id = :p",
                p=plan["id"],
            )
        }
    pins, unplaced = [], []
    for s in sites:
        s = dict(s) | {"state": status_of(s)}
        pos = placed.get(s["id"])
        if pos is None:
            unplaced.append(s)
        else:
            pins.append(
                s | {"cx": float(pos["x"]) * plan["width"], "cy": float(pos["y"]) * plan["height"]}
            )
    r = (plan["width"] / 72) if plan else 0
    return {
        "plan": plan,
        "pins": pins,
        "unplaced": unplaced,
        "r": round(r, 1),
        "font": round(r * 0.66, 1),
        "counts": {
            k: sum(1 for p in pins + unplaced if p["state"] == k)
            for k in ("occupied", "owes", "open")
        },
    }


@router.get("/sitemap")
def sitemap_page(request: Request, show: str = "all"):
    show = show if show in ("all", "occupied", "owes", "open") else "all"
    with team_door(request) as d:
        prop = _prop_or_404(d)
        m = site_map(d, prop)
        return page(
            request,
            "team/sitemap.html",
            d,
            **_base(d, "community"),
            m=m,
            show=show,
            problem=request.query_params.get("problem"),
            placing=request.query_params.get("site", ""),
        )


@router.get("/sitemap/plan/{plan_id}")
def plan_image(request: Request, plan_id: uuid.UUID):
    with team_door(request) as d:
        row = d.row("SELECT media_type, content FROM inventory.site_plan WHERE id = :p", p=plan_id)
        if row is None:
            raise HTTPException(404)
        return Response(
            bytes(row["content"]),
            media_type=row["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


@router.post("/sitemap/plan")
async def file_plan(request: Request):
    """File a new plan for the property. It supersedes the current one, which is kept, and
    sites already placed carry over at the same place on the new image."""
    if not same_origin(request):
        raise HTTPException(403)
    with team_door(request) as d:
        form = await request.form()
        if not hmac.compare_digest(str(form.get("csrf", "")), d.csrf):
            raise HTTPException(403, "This page expired. Please go back and try again.")
        prop = _prop_or_404(d)
        upload = form.get("plan")
        data = (
            await upload.read(LARGEST + 1)
            if upload is not None and hasattr(upload, "read")
            else b""
        )
        try:
            if not data or len(data) > LARGEST:
                raise PlanRefused("size")
            media, w, h = image_facts(data)
            if not (200 <= w <= 20000 and 200 <= h <= 20000):
                raise PlanRefused("dimensions")
        except PlanRefused:
            return go("/team/sitemap?problem=plan#file", None)
        title = (str(form.get("title") or "").strip() or "Site plan")[:120]
        old = current_plan(d, prop["id"])
        if old:
            d.value(
                "UPDATE inventory.site_plan SET superseded_at = clock_timestamp() "
                "WHERE id = :p RETURNING id",
                p=old["id"],
            )
        new = d.value(
            "INSERT INTO inventory.site_plan (property_id, title, media_type, content, width, "
            "height, sha256) VALUES (:p, :t, :m, :c, :w, :h, :s) RETURNING id",
            p=prop["id"],
            t=title,
            m=media,
            c=data,
            w=w,
            h=h,
            s=sha256(data),
        )
        if old and str(form.get("carry", "yes")) == "yes":
            d.value(
                "WITH moved AS (INSERT INTO inventory.space_position (plan_id, space_id, x, y) "
                "SELECT :n, space_id, x, y FROM inventory.space_position_current "
                "WHERE plan_id = :o RETURNING 1) SELECT count(*) FROM moved",
                n=new,
                o=old["id"],
            )
    return go("/team/sitemap", "plan_filed")


def _fraction(raw) -> Decimal | None:
    try:
        v = Decimal(str(raw)).quantize(Decimal("0.00001"))
    except (InvalidOperation, ValueError):
        return None
    return v if Decimal(0) <= v <= Decimal(1) else None


@router.post("/sitemap/place")
async def place_site(request: Request):
    """Place one home site on the current plan, or move it."""
    if not same_origin(request):
        raise HTTPException(403)
    with team_door(request) as d:
        form = await request.form()
        if not hmac.compare_digest(str(form.get("csrf", "")), d.csrf):
            raise HTTPException(403, "This page expired. Please go back and try again.")
        prop = _prop_or_404(d)
        plan = current_plan(d, prop["id"])
        code = str(form.get("site") or "").strip()
        x, y = _fraction(form.get("x")), _fraction(form.get("y"))
        space = d.value(
            "SELECT id FROM inventory.space WHERE property_id = :p AND code = :c "
            "AND retired_at IS NULL",
            p=prop["id"],
            c=code,
        )
        if plan is None or space is None or x is None or y is None:
            return go("/team/sitemap?problem=place", None)
        d.value(
            "INSERT INTO inventory.space_position (plan_id, space_id, x, y) "
            "VALUES (:p, :s, :x, :y) RETURNING id",
            p=plan["id"],
            s=space,
            x=x,
            y=y,
        )
    return go("/team/sitemap", "site_placed")
