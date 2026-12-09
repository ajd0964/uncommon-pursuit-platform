"""Close proposals in the console (decision 0060): AI explanation drafts appear only when
the Principal has switched A27 on; the controller uses one, edited, and it becomes the
controller's explanation; bank match proposals are offered on the bank task; the property
manager sees them and cannot act. Synthetic community."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import guard_for
from upp.ai import service as ai
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_webclose_assist"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    with plain.connect() as c:
        prop = c.execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1")).scalar()
    yield {"app": create_app(plain, ledger), "plain": plain, "ledger": ledger, "prop": prop}
    plain.dispose()
    ledger.dispose()


def signed_in(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_guards():
    assert guard_for("/team/close/x/propose", "POST") == ("acct.close", "AE")
    assert guard_for("/team/close/x/proposal", "POST") == ("acct.close", "AE")


def test_controller_uses_an_ai_draft_and_sees_bank_proposals(world):
    c = signed_in(world, CONTROLLER)
    token = csrf(c.get("/team/close").text)
    r = c.post(
        "/team/close",
        data={"csrf": token, "entity_id": str(world["prop"]), "kind": "month", "month": "2026-11"},
        follow_redirects=False,
    )
    url = r.headers["location"].split("?")[0]
    c.post(f"{url}/prepare", data={"csrf": token})
    page = c.get(url).text
    assert "is switched off for this entity" in page and "Draft Explanations With AI" not in page
    assert "Proposed Matches" in page and "Propose Matches" in page

    # No statement is imported in the demonstration month: nothing to propose.
    with world["ledger"].connect() as conn:
        ids = dict(
            conn.execute(
                text(
                    "SELECT agent, id FROM close.task WHERE run_id = :r AND agent IN "
                    "('bank', 'flux')"
                ),
                {"r": url.rsplit("/", 1)[1]},
            ).all()
        )
    r = c.post(
        f"{url}/propose",
        data={"csrf": token, "task_id": str(ids["bank"])},
        follow_redirects=False,
    )
    assert "close_none" in r.headers["location"]

    with Session(world["plain"]) as s:
        ai.set_switch(s, "A27", world["prop"], "on", "close demonstration")
        s.commit()
    assert "Draft Explanations With AI" in c.get(url).text
    r = c.post(
        f"{url}/propose",
        data={"csrf": token, "task_id": str(ids["flux"])},
        follow_redirects=False,
    )
    assert "close_proposed" in r.headers["location"], r.headers["location"]
    page = c.get(url).text
    assert "AI Draft · Demonstration" in page
    pid = re.search(r'name="proposal_id" value="([^"]+)"', page).group(1)

    # The property manager sees the drafts and cannot use them.
    pm = signed_in(world)
    assert 'value="use"' not in pm.get(url).text  # no form without Edit
    queue = pm.get("/team/ai").text  # the AI queue sends a close draft to the close
    assert "Open In The Close" in queue and f"{url}#task-" in queue
    r = pm.post(
        f"{url}/proposal",
        data={"csrf": csrf(pm.get(url).text), "proposal_id": pid, "act": "use"},
    )
    assert r.status_code == 403

    r = c.post(
        f"{url}/proposal",
        data={
            "csrf": token,
            "proposal_id": pid,
            "act": "use",
            "text": "Conversion balances carried in on November 1.",
        },
        follow_redirects=False,
    )
    assert "close_accepted" in r.headers["location"], r.headers["location"]
    with world["ledger"].connect() as conn:
        note = conn.execute(
            text(
                "SELECT n.explanation, n.ai_action_id, r.decision FROM close.flux_note n "
                "JOIN ai.review r ON r.action_id = n.ai_action_id WHERE n.task_id = :t"
            ),
            {"t": ids["flux"]},
        ).one()
    assert note.explanation.startswith("Conversion balances") and note.decision == "edited"
    assert "Conversion balances carried in on November 1." in c.get(url).text
