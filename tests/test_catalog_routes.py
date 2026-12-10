"""Every built feature's link opens a page (QA 2026-12-09).

The Experience Delivery page, the dashboard tiles and the role editor link each feature to
its catalog route. A route with no page behind it sends the reader to an error, so every
feature that is live or partly built must name a route the app answers, or none."""

from __future__ import annotations

from starlette.routing import Match

from upp.access.catalog import FEATURES
from upp.web.app import create_app


def test_every_built_feature_route_is_a_page(admin):
    app = create_app()

    def answers(path: str) -> bool:
        scope = {"type": "http", "path": path.split("?")[0].split("#")[0], "method": "GET"}
        return any(r.matches(scope)[0] is Match.FULL for r in app.router.routes)

    broken = [
        (f.key, f.route)
        for f in FEATURES
        if f.status != "planned" and f.route and not answers(f.route)
    ]
    assert broken == []
