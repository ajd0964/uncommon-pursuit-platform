"""Purchase order screens (decision 0049): the list, a draft, approval by the authority the
caller's role holds, placing, receiving and the invoice match, and an order started from the
reorder list. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_web_orders"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def order_with(world, words):
    return q(
        world,
        "SELECT o.id FROM supply.purchase_order o JOIN supply.po_line l ON l.po_id = o.id "
        "WHERE l.description LIKE :w",
        w=f"%{words}%",
    )


def test_the_list_shows_orders_and_what_waits_on_the_caller(world):
    c = client(world)
    page = c.get("/team/maintenance/orders").text
    assert '<h1 class="serif">Purchase Orders</h1>' in page
    assert 'href="/team/maintenance/orders"' in c.get("/team/maintenance").text  # the tab
    assert "PO-KBX-0002" in page and "Waiting for approval" in page
    assert "yours to approve" in page  # the plumbing order, at the General Manager's level
    closed = c.get("/team/maintenance/orders?show=closed").text
    assert "Demo Heating &amp; Cooling" in closed


def test_the_manager_approves_within_authority_but_not_the_principals_order(world):
    c = client(world)
    kit = order_with(world, "rebuild kit")
    page = c.get(f"/team/maintenance/orders/{kit}").text
    assert "General Manager" in page and "Approve" in page and 'href="/team/calls/dial?to=' in page
    token = csrf(c, f"/team/maintenance/orders/{kit}")
    r = c.post(
        f"/team/maintenance/orders/{kit}/approve", data={"csrf": token}, follow_redirects=False
    )
    assert "done=order_approved" in r.headers["location"]
    tank = order_with(world, "pressure tank")
    page = c.get(f"/team/maintenance/orders/{tank}").text
    assert "Waiting for the Principal" in page and ">Approve<" not in page
    r = c.post(
        f"/team/maintenance/orders/{tank}/approve", data={"csrf": token}, follow_redirects=False
    )
    assert "problem=approve" in r.headers["location"]
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=tank) == "pending"


def test_placing_receiving_and_a_matching_invoice_close_the_order(world):
    c = client(world)
    kit = order_with(world, "rebuild kit")
    token = csrf(c, f"/team/maintenance/orders/{kit}")
    c.post(f"/team/maintenance/orders/{kit}/place", data={"csrf": token})
    page = c.get(f"/team/maintenance/orders/{kit}").text
    assert "Record What Arrived" in page
    form = {"csrf": token, "packing_slip": "PS-77"}
    for name in re.findall(r'name="(got_[^"]+)"', page):
        form[name] = re.search(rf'name="{name}" value="([^"]+)"', page).group(1)
    r = c.post(f"/team/maintenance/orders/{kit}/receive", data=form, follow_redirects=False)
    assert "done=order_received" in r.headers["location"]
    r = c.post(
        f"/team/maintenance/orders/{kit}/invoice",
        data={
            "csrf": token,
            "invoice_number": "DP-5521",
            "invoice_date": str(date.today()),
            "amount": "382.50",
        },
        follow_redirects=False,
    )
    assert "done=invoice_matched" in r.headers["location"]
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=kit) == "closed"


def test_an_order_starts_from_the_reorder_list(world):
    c = client(world)
    page = c.get("/team/maintenance/parts").text
    assert "Start An Order" in page
    vendor = q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        "WHERE p.organization_name = 'Demo Appliance Service'",
    )
    token = csrf(c, "/team/maintenance/parts")
    r = c.post(
        "/team/maintenance/orders-from-reorder",
        data={"csrf": token, "vendor_id": str(vendor)},
        follow_redirects=False,
    )
    assert "done=order_drafted" in r.headers["location"]
    page = c.get(r.headers["location"].split("?")[0]).text
    assert "Dryer vent hose" in page and "Submit For Approval" in page
