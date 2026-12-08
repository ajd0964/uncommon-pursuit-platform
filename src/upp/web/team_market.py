"""The Market tab on every property record (decision 0035): the property's comparable
properties, their latest rent and occupancy with the date and source of each reading, the
property's position against them, and the forms to add a comp, record a reading or load a
market report. The same figures feed the portfolio's KPI tiles on the vs Market basis."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from upp.market import service as market
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_detail import _prop_or_404, _today_at
from upp.web.team_portfolio import UNIT_TYPES

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "comp_added": ("ok", "Comp added. Record its first reading to bring it into the market."),
        "comp_removed": ("ok", "Comp taken out of the set. Its readings stay on the record."),
        "reading_recorded": ("ok", "Reading recorded."),
        "readings_imported": ("ok", "Market report loaded. Every reading is on the record."),
        "readings_empty": ("guidance", "Please choose a file or paste its rows."),
    }
)

BACK = "/team/community/market"
LONGEST_FILE = 1_000_000


def _render(request: Request, d, problem: str | None = None, status_code: int = 200):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    conn = d.session.connection()
    data = market.summary(conn, prop["id"], today=today, unit_types=UNIT_TYPES)
    response = page(
        request,
        "team/market.html",
        d,
        **_base(d, "community"),
        **data,
        recent=market.readings(conn, prop["id"]),
        sources=market.SOURCES,
        source_words=market.SOURCE_WORDS,
        fresh_days=market.FRESH_DAYS,
        min_comps=market.MIN_COMPS,
        columns=market.CSV_COLUMNS,
        today=today,
        problem=problem,
    )
    response.status_code = status_code
    return response


def _refused(request: Request, why: str):
    with team_door(request) as d:
        return _render(request, d, problem=why, status_code=422)


@router.get("/community/market")
def market_page(request: Request):
    with team_door(request) as d:
        return _render(request, d)


def _text(form: dict, key: str, limit: int = 120) -> str | None:
    v = (form.get(key) or "").strip()
    return v[:limit] if v else None


def _number(form: dict, key: str, kind=Decimal):
    raw = (form.get(key) or "").replace(",", "").replace("$", "").replace("%", "").strip()
    if not raw:
        return None
    try:
        return kind(raw)
    except (ValueError, ArithmeticError):
        raise market.MarketRefused(f"{raw} is not a number.") from None


@router.post("/community/market/comps")
async def add_comp(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            market.add_comp(
                d.session.connection(),
                prop["id"],
                name=_text(form, "name") or "",
                operator=_text(form, "operator"),
                locality=_text(form, "locality"),
                region=_text(form, "region", 2),
                distance_mi=_number(form, "distance_mi"),
                units=_number(form, "units", int),
                year_built=_number(form, "year_built", int),
                age_qualified={"yes": True, "no": False}.get(form.get("age_qualified", "")),
                notes=_text(form, "notes", 300),
            )
        except market.MarketRefused as why:
            d.session.rollback()
            return _render(request, d, problem=f"The comp was not added. {why}", status_code=422)
    return go(BACK, "comp_added")


@router.post("/community/market/comps/{comp_id}/remove")
async def remove_comp(request: Request, comp_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            market.remove_comp(d.session.connection(), prop["id"], comp_id)
        except market.MarketRefused as why:
            return _render(request, d, problem=str(why), status_code=422)
    return go(BACK, "comp_removed")


@router.post("/community/market/readings")
async def record_reading(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            try:
                comp_id = uuid.UUID(form.get("comp_id", ""))
                observed = date.fromisoformat(form.get("observed_on", ""))
            except ValueError:
                raise market.MarketRefused("Please choose the comp and the day observed.") from None
            market.record(
                d.session.connection(),
                prop["id"],
                comp_id,
                observed_on=observed,
                rent=_number(form, "rent"),
                occupancy=_number(form, "occupancy"),
                source=form.get("source", ""),
                source_note=_text(form, "source_note", 300),
                today=_today_at(prop),
            )
        except market.MarketRefused as why:
            return _render(
                request, d, problem=f"The reading was not recorded. {why}", status_code=422
            )
    return go(BACK, "reading_recorded")


@router.post("/community/market/import")
async def import_readings(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
    upload = form.get("file")
    raw = (form.get("rows") or "").strip()
    if isinstance(upload, UploadFile) and upload.filename:
        data = await upload.read(LONGEST_FILE + 1)
        if len(data) > LONGEST_FILE:
            return _refused(request, "The file was not loaded. It can be at most 1 MB.")
        raw = data.decode("utf-8-sig", errors="replace")
    if not raw:
        return go(BACK, "readings_empty")
    with team_door(request) as d:
        prop = _prop_or_404(d)
        conn = d.session.connection()
        nested = conn.begin_nested()
        try:
            market.import_readings(conn, prop["id"], raw, today=_today_at(prop))
            nested.commit()
        except market.MarketRefused as why:
            nested.rollback()
            return _render(request, d, problem=f"Nothing was loaded. {why}", status_code=422)
    return go(BACK, "readings_imported")


@router.get("/community/market.csv")
def market_csv(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        today = _today_at(prop)
        rows = market.comps(d.session.connection(), prop["id"], today)
        code = d.value("SELECT shortcode FROM entity.entity WHERE id = :p", p=prop["id"])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "Comp",
            "Operator",
            "Locality",
            "Distance mi",
            "Units",
            "Year built",
            "Rent",
            "Rent observed",
            "Rent source",
            "Occupancy %",
            "Occupancy observed",
            "Occupancy source",
            "Fresh",
        ]  # fmt: skip
    )
    for r in rows:
        w.writerow(
            [
                r["name"],
                r["operator"] or "",
                r["locality"] or "",
                r["distance_mi"] or "",
                r["units"] or "",
                r["year_built"] or "",
                r["rent"] or "",
                r["rent_on"] or "",
                r["rent_source"] or "",
                r["occupancy_pct"] or "",
                r["occupancy_on"] or "",
                r["occupancy_source"] or "",
                "no" if r["stale"] else "yes",
            ]  # fmt: skip
        )
    name = f"{code}_MarketComps_{today:%Y-%m-%d}_v01.csv"
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
