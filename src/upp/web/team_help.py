"""Process Help (decision 0078): every process on the platform as a swimlane chart, its
steps in words and the rules the platform holds it to.

The index lists the processes a person can see: a chart opens with View on the feature the
process belongs to, the same right that opens the feature's own screens. A screen that a
process is worked on shows a How This Works link to it."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from markupsafe import Markup

from upp.help import chart
from upp.help.flows import ALL, BY_KEY, GROUPS
from upp.help.units import UNITS
from upp.web.core import page, templates
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team")


def _visible(can) -> list:
    return [f for f in ALL if can(f.feature)]


def for_path(path: str, can) -> list[dict]:
    """The processes worked on the screen at `path` that the caller may see, for the How
    This Works link."""
    out = []
    for f in ALL:
        s = f.screen.rstrip("/")
        if (path == s or path.startswith(s + "/")) and can(f.feature):
            out.append({"key": f.key, "name": f.name, "depth": len(s)})
    if not out:
        return []
    deepest = max(x["depth"] for x in out)
    return [x for x in out if x["depth"] == deepest]


templates.env.globals["process_help"] = for_path


@router.get("/help")
def help_index(request: Request):
    with team_door(request) as d:
        flows = _visible(d.can)
        groups = [(g, [f for f in flows if f.group == g]) for g in GROUPS]
        return page(
            request,
            "team/help.html",
            d,
            groups=[(g, fs) for g, fs in groups if fs],
            count=len(flows),
            **_base(d, "help"),
        )


@router.get("/help/{key}")
def help_flow(request: Request, key: str):
    f = BY_KEY.get(key)
    if f is None:
        raise HTTPException(404, "No such process.")
    with team_door(request) as d:
        if not d.can(f.feature):
            raise HTTPException(403, "This process belongs to a feature your roles do not show.")
        steps = [s for s in f.steps if s.kind in ("step", "decision")]
        related = [BY_KEY[k] for k in f.related if k in BY_KEY and d.can(BY_KEY[k].feature)]
        return page(
            request,
            "team/help_flow.html",
            d,
            flow=f,
            svg=Markup(chart.svg(f, "app")),
            steps=steps,
            related=related,
            unit=UNITS[f.key],
            **_base(d, "help"),
        )
