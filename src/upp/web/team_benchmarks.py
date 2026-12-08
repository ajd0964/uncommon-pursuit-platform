"""Benchmarks (decision 0048): every property against industry benchmarks, its peer
cohort and its local market, the variance metric by metric, and the improvements
suggested where it trails, ranked by what the gap is worth. Suggestions are advisory;
a person accepts, defers or declines each, and the decision is recorded.

Two screens: the Benchmarks tab on the property record, and the portfolio's Benchmarks
page, which also holds the benchmark sources and the form to load published figures."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from upp.benchmark import metrics as M
from upp.benchmark import service as bench
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_detail import _prop_or_404, _today_at
from upp.web.team_portfolio import UNIT_TYPES

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "bench_decided": ("ok", "Decision recorded on the suggestion."),
        "bench_loaded": ("ok", "Benchmark figures loaded. Each one carries its source and date."),
        "bench_empty": ("guidance", "Please choose a file or paste its rows."),
        "bench_source": ("ok", "Source added."),
        "bench_license": ("ok", "Licence marked."),
    }
)

TAB = "/team/community/benchmarks"
PAGE = "/team/benchmarks"
LONGEST_FILE = 2_000_000


# Showing a figure on its metric's terms ------------------------------------------------------


def show(metric: M.Metric, v) -> str:
    if v is None:
        return "—"
    v = Decimal(v)
    if metric.unit == "pct":
        return f"{v:.1f}%"
    if metric.unit in ("usd_month", "usd_year"):
        return f"${v:,.0f}"
    if metric.unit == "hours":
        return f"{v:.1f} h"
    return f"{v:.1f} / 5"


def show_gap(metric: M.Metric, g: dict | None) -> str:
    if not g:
        return ""
    v = g["gap"]
    if metric.unit == "pct":
        return f"{v:+.1f} pts"
    if metric.unit in ("usd_month", "usd_year"):
        return f"{'+' if v >= 0 else '-'}${abs(v):,.0f}"
    if metric.unit == "hours":
        return f"{v:+.1f} h"
    return f"{v:+.1f}"


def dollars(v) -> str:
    return f"${Decimal(v):,.0f}"


def _helpers() -> dict:
    return {
        "show": show,
        "show_gap": show_gap,
        "dollars": dollars,
        "class_words": M.CLASS_WORDS,
        "size_words": M.SIZE_WORDS,
        "stat_words": M.STATISTIC_WORDS,
        "conf_words": M.CONFIDENCE_WORDS,
        "decision_words": bench.DECISION_WORDS,
        "decisions": bench.DECISIONS,
        "groups": M.GROUPS,
        "min_peers": bench.MIN_PEERS,
    }


def _portfolio(d, today: date) -> dict:
    ids = d.all_properties or d.team_properties
    return bench.portfolio(d.session.connection(), ids, today=today, unit_types=UNIT_TYPES)


# The property's Benchmarks tab ---------------------------------------------------------------


def _render_tab(request: Request, d, problem: str | None = None, status_code: int = 200):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    data = _portfolio(d, today)
    v = next(p for p in data["properties"] if p["profile"]["id"] == prop["id"])
    response = page(
        request,
        "team/benchmarks.html",
        d,
        **_base(d, "community"),
        v=v,
        gaps=bench._one_per_gap(v["suggestions"]),
        today=today,
        problem=problem,
        **_helpers(),
    )
    response.status_code = status_code
    return response


@router.get("/community/benchmarks")
def benchmarks_tab(request: Request):
    with team_door(request) as d:
        return _render_tab(request, d)


@router.post("/community/benchmarks/decide")
async def decide(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            bench.decide(
                d.session.connection(),
                prop["id"],
                metric=form.get("metric", ""),
                action_key=form.get("action_key", ""),
                decision=form.get("decision", ""),
                note=form.get("note"),
            )
        except bench.BenchmarkRefused as why:
            d.session.rollback()
            return _render_tab(request, d, problem=f"Nothing was recorded. {why}", status_code=422)
    back = form.get("back") if form.get("back") in (TAB, PAGE) else TAB
    return go(back, "bench_decided")


@router.get("/community/benchmarks.csv")
def benchmarks_csv(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        today = _today_at(prop)
        data = _portfolio(d, today)
        v = next(p for p in data["properties"] if p["profile"]["id"] == prop["id"])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "Metric",
            "Ours",
            "Basis",
            "Industry",
            "Industry statistic",
            "Industry source",
            "Industry period end",
            "Industry published",
            "Industry confidence",
            "Industry citation",
            "Gap to industry",
            "Top quartile",
            "Peer median",
            "Peers",
            "Gap to peers",
            "Market",
            "Gap to market",
            "Annual or cash impact",
            "Impact kind",
        ]  # fmt: skip
    )
    for line in v["lines"]:
        m, ind = line["metric"], line["industry"]
        imp = line["impact"]
        w.writerow(
            [
                m.label,
                line["ours"] if line["ours"] is not None else "",
                line["waiting"] or line["basis"],
                ind["value"] if ind else "",
                ind["statistic"] if ind else "",
                ind["source_name"] if ind else "",
                ind["period_end"] if ind else "",
                ind["published_on"] if ind else "",
                ind["confidence"] if ind else "",
                ind["citation"] if ind else "",
                line["vs_industry"]["gap"] if line["vs_industry"] else "",
                line["top"]["value"] if line["top"] else "",
                line["peer"] if line["peer"] is not None else "",
                line["peer_n"],
                line["vs_peer"]["gap"] if line["vs_peer"] else "",
                line["market"] if line["market"] is not None else "",
                line["vs_market"]["gap"] if line["vs_market"] else "",
                f"{imp['amount']:.2f}" if imp else "",
                imp["kind"] if imp else "",
            ]  # fmt: skip
        )
    code = v["profile"]["shortcode"]
    name = f"{code}_BenchmarkVariance_{today:%Y-%m-%d}_v01.csv"
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# The portfolio's Benchmarks page -------------------------------------------------------------


def _render_page(request: Request, d, problem: str | None = None, status_code: int = 200):
    ctx = _base(d, "benchmarks")
    today = _today_at(ctx["prop"]) if ctx["prop"] else date.today()
    data = _portfolio(d, today)
    conn = d.session.connection()
    headline = ("occupancy", "avg_rent", "noi_margin", "opex_per_unit", "delinquency",
                "response_hours", "review_rating")  # fmt: skip
    response = page(
        request,
        "team/benchmarks_portfolio.html",
        d,
        **{**ctx, "scope": None},
        data=data,
        headline=[M.BY_KEY[k] for k in headline],
        sources=bench.sources(conn),
        recent=bench.recent(conn),
        columns=bench.CSV_COLUMNS,
        metric_keys=[m.key for m in M.METRICS],
        metric_labels={m.key: m.label for m in M.METRICS},
        today=today,
        problem=problem,
        **_helpers(),
    )
    response.status_code = status_code
    return response


@router.get("/benchmarks")
def benchmarks_page(request: Request):
    with team_door(request) as d:
        return _render_page(request, d)


@router.post("/benchmarks/import")
async def import_figures(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
    upload = form.get("file")
    raw = (form.get("rows") or "").strip()
    if isinstance(upload, UploadFile) and upload.filename:
        data = await upload.read(LONGEST_FILE + 1)
        if len(data) > LONGEST_FILE:
            with team_door(request) as d:
                return _render_page(request, d, "Nothing was loaded. A file can be at most 2 MB.",
                                    422)  # fmt: skip
        raw = data.decode("utf-8-sig", errors="replace")
    if not raw:
        return go(PAGE, "bench_empty")
    with team_door(request) as d:
        conn = d.session.connection()
        nested = conn.begin_nested()
        try:
            bench.import_readings(conn, raw, today=date.today())
            nested.commit()
        except bench.BenchmarkRefused as why:
            nested.rollback()
            return _render_page(request, d, problem=f"Nothing was loaded. {why}", status_code=422)
    return go(PAGE, "bench_loaded")


@router.post("/benchmarks/sources")
async def add_source(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            bench.add_source(
                d.session.connection(),
                key=form.get("key", ""),
                name=form.get("name", ""),
                publisher=form.get("publisher", ""),
                kind=form.get("kind", ""),
                url=(form.get("url") or "").strip() or None,
                license_terms=(form.get("license_terms") or "").strip()[:500] or None,
                cost_note=(form.get("cost_note") or "").strip()[:200] or None,
            )
        except bench.BenchmarkRefused as why:
            d.session.rollback()
            return _render_page(request, d, problem=f"The source was not added. {why}",
                                status_code=422)  # fmt: skip
    return go(PAGE, "bench_source")


@router.post("/benchmarks/sources/{source_id}/license")
async def mark_license(request: Request, source_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            bench.set_license(d.session.connection(), source_id, form.get("held") == "yes")
        except bench.BenchmarkRefused as why:
            d.session.rollback()
            return _render_page(request, d, problem=str(why), status_code=422)
    return go(PAGE, "bench_license")
