"""Review comment (decision 0038): the console sidebar folds away and back, and every
page opens the way it was left. Synthetic community only."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_rail"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def app(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield create_app(plain, ledger)
    plain.dispose()
    ledger.dispose()


def test_sidebar_folds_and_every_page_remembers(app):
    c = TestClient(app, base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    page = c.get("/team/portfolio").text
    assert 'class="console inst"' in page and 'aria-expanded="true"' in page
    assert 'aria-controls="console-rail"' in page and 'id="console-rail"' in page
    r = c.get("/team/rail?next=/team/sites", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/team/sites"
    assert "upp_rail=closed" in r.headers["set-cookie"]
    closed = c.get("/team/sites").text
    assert 'class="console inst rail-closed"' in closed and 'aria-expanded="false"' in closed
    assert "Show the sidebar" in closed
    again = c.get("/team/rail?next=https://elsewhere.example/", follow_redirects=False)
    assert again.headers["location"] == "/team/portfolio"  # never leaves the console
    assert "upp_rail=open" in again.headers["set-cookie"]
    assert 'class="console inst"' in c.get("/team/community").text
