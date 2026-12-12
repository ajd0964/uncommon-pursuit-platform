"""Accounts Payable in the console (decision 0050): every vendor invoice through the seven
stages Ara set on 2026-12-08 (receipt of invoice, approval of invoice, entry of invoice,
request for payment, approval of payment, payment issued, invoice marked paid), payment
requests by direct ACH or the payables network, how each property pays, and each vendor's
terms and verified bank account."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.exc import DBAPIError

from upp.notify import events
from upp.payables import portal
from upp.payables import service as ap
from upp.payables.bank import BankRefused
from upp.payables.rails import RETURN_CODES
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, _today, properties, team_door
from upp.web.team_comms import sender

router = APIRouter(prefix="/team/payables")

FLASHES.update(
    {
        "ap_received": ("ok", "Invoice received. The vendor has its acknowledgment."),
        "ap_approved": ("ok", "Invoice approved."),
        "ap_entered": ("ok", "Invoice entered and posted to Vendor payables."),
        "ap_held": ("ok", "Invoice held. The vendor has the reason and the new date."),
        "ap_unheld": ("ok", "Hold released. The invoice is back where it was."),
        "ap_voided": ("ok", "Invoice voided."),
        "ap_requested": ("ok", "Payment requested. Someone else approves it next."),
        "ap_pay_approved": ("ok", "Payment approved. It is ready to issue."),
        "ap_issued": ("ok", "Payment issued. Each vendor has its remittance advice."),
        "ap_paid": ("ok", "Marked paid. Every invoice in it is paid."),
        "ap_cancelled": ("ok", "Request cancelled. Its invoices are back at entry."),
        "ap_returned": ("ok", "Return recorded. The invoices are open again and the vendor told."),
        "ap_settings": ("ok", "Payment settings saved."),
        "ap_terms": ("ok", "Terms saved."),
        "ap_bank_added": (
            "ok",
            "Bank account on file. Someone else verifies it by calling the vendor at the number "
            "on the register.",
        ),
        "ap_invited": (
            "ok",
            "Invitation sent. The link lets them set a password and an authenticator, once, "
            "within seven days.",
        ),
        "ap_contact_ended": ("ok", "Contact ended. Their sign-in no longer works."),
        "ap_bank_verified": (
            "ok",
            "Verified. The account can be paid once the waiting period ends.",
        ),
    }
)

SHOWS = tuple(k for k, _ in ap.STAGES) + ("held", "voided", "open")


def _ledger(request: Request):
    return request.app.state.ledger


def _today_for(d) -> date:
    props = properties(d)
    return _today(props[0]["time_zone"]) if props else date.today()


def _is_principal(d) -> bool:
    return bool(d.held) and any(r.get("key") == "principal" for r in d.held.roles)


def _money(raw: str | None) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v > 0 else None


def _pct(raw: str | None) -> Decimal | None:
    """A percent typed as 2 or 2.0 or 2%; blank is none."""
    raw = (raw or "").replace("%", "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw).quantize(Decimal("0.001"))
    except InvalidOperation as e:
        raise ValueError("not a percent") from e


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _vendors(d) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT v.id, p.organization_name AS name FROM service.vendor v "
            "JOIN identity.party p ON p.id = v.party_id WHERE v.retired_at IS NULL "
            "AND (v.home_property_id = ANY(:p) OR EXISTS (SELECT 1 FROM service.vendor_property "
            "vp WHERE vp.vendor_id = v.id AND vp.property_id = ANY(:p))) ORDER BY 2",
            p=d.team_properties,
        )
    ]


def _bill_or_404(d, bill_id) -> dict:
    if d.value("SELECT 1 FROM payables.bill WHERE id = :b", b=bill_id) is None:
        raise HTTPException(404, "No such invoice at your properties.")
    return ap.bill(d.session.connection(), bill_id)


def _run_or_404(d, run_id) -> dict:
    if d.value("SELECT 1 FROM payables.run WHERE id = :r", r=run_id) is None:
        raise HTTPException(404, "No such payment request at your properties.")
    return ap.run(d.session.connection(), run_id)


def _names(d, ids) -> dict:
    ids = [i for i in ids if i]
    if not ids:
        return {}
    return {
        r["id"]: r["name"]
        for r in d.rows(
            "SELECT id, coalesce(organization_name, concat_ws(' ', given_name, family_name)) "
            "AS name FROM identity.party WHERE id = ANY(:i)",
            i=ids,
        )
    }


# Accounts Payable ---------------------------------------------------------------------------


@router.get("")
def payables_page(request: Request, show: str = "open"):
    show = show if show in SHOWS else "open"
    with team_door(request) as d:
        ctx = _base(d, "payables")
        today = _today_for(d)
        conn = d.session.connection()
        everything = ap.bills(conn, d.team_properties)
        counts = {k: sum(1 for b in everything if b["status"] == k) for k in SHOWS}
        counts["open"] = sum(
            1 for b in everything if b["status"] not in ("issued", "paid", "voided")
        )
        shown = (
            [b for b in everything if b["status"] not in ("issued", "paid", "voided")]
            if show == "open"
            else [b for b in everything if b["status"] == show]
        )
        return page(
            request,
            "team/payables.html",
            d,
            **ctx,
            today=today,
            bills=shown,
            counts=counts,
            show=show,
            stages=ap.STAGES,
            words=ap.STATUS_WORDS,
            m=ap.measures(conn, d.team_properties, today),
            runs=ap.runs(conn, d.team_properties, limit=8),
            run_words=ap.RUN_WORDS,
            rail_words=ap.RAIL_WORDS,
            vendors=_vendors(d),
            to_verify=d.rows(
                "SELECT b.vendor_id, b.source, b.added_at, f.last4, p.organization_name AS name "
                "FROM payables.vendor_bank b CROSS JOIN LATERAL vault.bank_facts(b.token) f "
                "JOIN service.vendor v ON v.id = b.vendor_id "
                "JOIN identity.party p ON p.id = v.party_id "
                "WHERE b.retired_at IS NULL AND b.verified_at IS NULL ORDER BY b.added_at"
            ),
            sources=ap.SOURCES,
            problem=request.query_params.get("problem"),
        )


@router.post("/invoices")
async def receive(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        today = _today_for(d)
        amount = _money(form.get("amount"))
        bill_date = _day(form.get("bill_date"))
        received_on = _day(form.get("received_on")) or today
        try:
            vendor_id = uuid.UUID(form.get("vendor_id", ""))
        except ValueError:
            vendor_id = None
        if vendor_id not in {v["id"] for v in _vendors(d)} or not amount or not bill_date:
            return go("/team/payables?problem=receive#receive")
        party, prop = d.party_id, props[0]["id"]
    try:
        new = ap.receive_invoice(
            _ledger(request),
            property_id=prop,
            vendor_id=vendor_id,
            number=form.get("number", ""),
            bill_date=bill_date,
            received_on=received_on,
            amount=amount,
            memo=form.get("memo"),
            by_party=party,
            sender=sender(request),
        )
    except ap.Refused as e:
        return go("/team/payables?problem=" + _problem(e) + "#receive")
    events.after(request, lambda s: events.invoice_received(s, sender(request), new))
    return go(f"/team/payables/invoices/{new}", "ap_received")


def _problem(e: Exception) -> str:
    words = str(e).lower()
    for key in ("already", "authority", "someone other", "come to", "only", "w-9", "bank"):
        if key in words:
            return key.replace(" ", "_").replace("-", "")
    return "refused"


@router.get("/invoices/{bill_id}")
def invoice_page(request: Request, bill_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "payables")
        today = _today_for(d)
        b = _bill_or_404(d, bill_id)
        conn = d.session.connection()
        lines = ap.bill_lines(conn, bill_id)
        payment = d.row(
            "SELECT pay.*, r.id AS run_id, r.pay_on, r.status::text AS run_status, r.rail, "
            "r.requested_by_party, r.requested_at, r.approved_by_party, r.approved_at, "
            "r.issued_by_party, r.issued_at, r.paid_on FROM payables.payment_bill pb "
            "JOIN payables.payment pay ON pay.id = pb.payment_id JOIN payables.run r "
            "ON r.id = pay.run_id WHERE pb.bill_id = :b AND pay.status NOT IN ('cancelled') "
            "ORDER BY r.requested_at DESC LIMIT 1",
            b=bill_id,
        )
        payment = dict(payment) if payment else None
        names = _names(
            d,
            [
                b["received_by_party"],
                b["approved_by_party"],
                b["entered_by_party"],
                payment and payment["requested_by_party"],
                payment and payment["approved_by_party"],
                payment and payment["issued_by_party"],
            ],
        )
        live = payment and payment["status"] != "returned"
        track = [
            ("received", b["received_at"], names.get(b["received_by_party"])),
            ("approved", b["approved_at"], names.get(b["approved_by_party"])),
            ("entered", b["entered_at"], names.get(b["entered_by_party"])),
            (
                "requested",
                live and payment["requested_at"],
                live and names.get(payment["requested_by_party"]),
            ),
            (
                "payment_approved",
                live and payment["approved_at"],
                live and names.get(payment["approved_by_party"]),
            ),
            (
                "issued",
                live and payment["issued_at"],
                live and names.get(payment["issued_by_party"]),
            ),
            ("paid", b["paid_at"], None),
        ]
        notices = d.rows(
            "SELECT n.kind, n.at, m.subject, m.body, m.status, m.status_reason, m.to_value "
            "FROM payables.notice n JOIN comms.message m ON m.id = n.message_id "
            "WHERE n.bill_id = :b OR n.payment_id IN (SELECT payment_id FROM "
            "payables.payment_bill WHERE bill_id = :b) ORDER BY n.at DESC",
            b=bill_id,
        )
        limit = ap.gm_authority(conn, today)
        return page(
            request,
            "team/payables_invoice.html",
            d,
            **ctx,
            b=b,
            lines=lines,
            payment=payment,
            track=track,
            words=ap.STATUS_WORDS,
            stands=ap.where_it_stands(conn, bill_id, today),
            plan=ap.plan_for(conn, b, today)
            if b["status"] in ("received", "approved", "entered")
            else None,
            notices=notices,
            coding=ap.CODING,
            limit=limit,
            needs_principal=b["amount"] > limit,
            is_principal=_is_principal(d),
            today=today,
            method_words=ap.METHOD_WORDS,
            problem=request.query_params.get("problem"),
        )


async def _act(request: Request, bill_id: uuid.UUID, step):
    back = f"/team/payables/invoices/{bill_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _bill_or_404(d, bill_id)
        who = {"party": d.party_id, "principal": _is_principal(d), "today": _today_for(d)}
    try:
        done = step(form, who)
    except ap.Refused as e:
        return go(back + "?problem=" + _problem(e))
    return go(back, done)


@router.post("/invoices/{bill_id}/approve")
async def approve(request: Request, bill_id: uuid.UUID):
    def step(form, who):
        ap.approve_invoice(
            _ledger(request),
            bill_id,
            by_party=who["party"],
            is_principal=who["principal"],
            today=who["today"],
        )
        return "ap_approved"

    return await _act(request, bill_id, step)


def _service_day(raw: str | None):
    """A service period date on an entered line: blank is no date, anything else must be a
    day. Refused, not None, so a mistyped date is not silently dropped from the line."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as e:
        raise ap.Refused("A service date is a day, such as 2027-01-01.") from e


@router.post("/invoices/{bill_id}/enter")
async def enter(request: Request, bill_id: uuid.UUID):
    def step(form, who):
        lines = []
        for i in range(1, 5):
            amount = _money(form.get(f"amount_{i}"))
            account = form.get(f"account_{i}", "")
            if amount:
                lines.append(
                    ap.Line(
                        account,
                        amount,
                        (form.get(f"desc_{i}") or "").strip() or None,
                        service_from=_service_day(form.get(f"from_{i}")),
                        service_to=_service_day(form.get(f"to_{i}")),
                    )
                )
        ap.enter_invoice(_ledger(request), bill_id, lines=lines, by_party=who["party"])
        return "ap_entered"

    return await _act(request, bill_id, step)


@router.post("/invoices/{bill_id}/hold")
async def hold(request: Request, bill_id: uuid.UUID):
    def step(form, who):
        until = _day(form.get("until"))
        if until is None:
            raise ap.Refused("only: a new date is needed")
        ap.hold_bill(
            _ledger(request),
            bill_id,
            why=form.get("why", ""),
            until=until,
            by_party=who["party"],
            today=who["today"],
            sender=sender(request),
        )
        return "ap_held"

    return await _act(request, bill_id, step)


@router.post("/invoices/{bill_id}/release-hold")
async def unhold(request: Request, bill_id: uuid.UUID):
    def step(form, who):
        ap.release_hold(_ledger(request), bill_id, by_party=who["party"])
        return "ap_unheld"

    return await _act(request, bill_id, step)


@router.post("/invoices/{bill_id}/void")
async def void(request: Request, bill_id: uuid.UUID):
    def step(form, who):
        ap.void_bill(
            _ledger(request),
            bill_id,
            why=form.get("why", ""),
            by_party=who["party"],
            today=who["today"],
        )
        return "ap_voided"

    return await _act(request, bill_id, step)


# Payment requests -----------------------------------------------------------------------------


@router.get("/requests")
def requests_page(request: Request, pay_on: str = ""):
    with team_door(request) as d:
        ctx = _base(d, "payment_requests")
        today = _today_for(d)
        props = properties(d)
        conn = d.session.connection()
        o = ap.origination(conn, props[0]["id"]) if props else None
        when = _day(pay_on) or (ap.next_pay_date(conn, props[0]["id"], today) if o else today)
        groups = ap.candidates(conn, props[0]["id"], when, o["rail"], ap.now_utc()) if o else []
        cal = ap.calendar(conn, props[0]["id"], today) if o else []
        return page(
            request,
            "team/payables_requests.html",
            d,
            **ctx,
            today=today,
            pay_on=when,
            o=o,
            groups=groups,
            ready=sum(g["total"] for g in groups if not g["stop"]),
            saved=sum(g["discount"] for g in groups if not g["stop"]),
            calendar=cal,
            runs=ap.runs(conn, d.team_properties),
            run_words=ap.RUN_WORDS,
            rail_words=ap.RAIL_WORDS,
            problem=request.query_params.get("problem"),
        )


@router.post("/requests")
async def make_request(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        when = _day(form.get("pay_on")) or _today_for(d)
        party, prop = d.party_id, props[0]["id"]
    try:
        run_id = ap.request_payment(
            _ledger(request), property_id=prop, pay_on=when, by_party=party, now=ap.now_utc()
        )
    except ap.Refused as e:
        return go(f"/team/payables/requests?pay_on={when}&problem=" + _problem(e))
    events.after(request, lambda s: events.payment_requested(s, sender(request), run_id))
    return go(f"/team/payables/requests/{run_id}", "ap_requested")


@router.get("/requests/{run_id}")
def request_page(request: Request, run_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "payment_requests")
        r = _run_or_404(d, run_id)
        conn = d.session.connection()
        payments = ap.run_payments(conn, run_id)
        names = _names(d, [r["requested_by_party"], r["approved_by_party"], r["issued_by_party"]])
        return page(
            request,
            "team/payables_request.html",
            d,
            **ctx,
            r=r,
            payments=payments,
            total=sum(p["amount"] for p in payments if p["status"] != "cancelled"),
            names=names,
            run_words=ap.RUN_WORDS,
            rail_words=ap.RAIL_WORDS,
            method_words=ap.METHOD_WORDS,
            return_codes=RETURN_CODES,
            today=_today_for(d),
            problem=request.query_params.get("problem"),
        )


async def _run_act(request: Request, run_id: uuid.UUID, step):
    back = f"/team/payables/requests/{run_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _run_or_404(d, run_id)
        who = {"party": d.party_id, "today": _today_for(d)}
    try:
        done = step(form, who)
    except ap.Refused as e:
        return go(back + "?problem=" + _problem(e))
    return go(back, done)


@router.post("/requests/{run_id}/approve")
async def approve_request(request: Request, run_id: uuid.UUID):
    def step(form, who):
        ap.approve_payment(_ledger(request), run_id, by_party=who["party"], now=ap.now_utc())
        return "ap_pay_approved"

    return await _run_act(request, run_id, step)


@router.post("/requests/{run_id}/issue")
async def issue_request(request: Request, run_id: uuid.UUID):
    def step(form, who):
        ap.issue_payment(
            _ledger(request),
            run_id,
            by_party=who["party"],
            now=ap.now_utc(),
            sender=sender(request),
        )
        events.after(request, lambda s: events.vendor_paid(s, sender(request), run_id))
        return "ap_issued"

    return await _run_act(request, run_id, step)


@router.post("/requests/{run_id}/paid")
async def mark_paid(request: Request, run_id: uuid.UUID):
    def step(form, who):
        ap.mark_paid(
            _ledger(request), run_id, on=_day(form.get("on")) or who["today"], by_party=who["party"]
        )
        return "ap_paid"

    return await _run_act(request, run_id, step)


@router.post("/requests/{run_id}/cancel")
async def cancel_request(request: Request, run_id: uuid.UUID):
    def step(form, who):
        ap.cancel_run(_ledger(request), run_id, why=form.get("why", ""), by_party=who["party"])
        return "ap_cancelled"

    return await _run_act(request, run_id, step)


@router.post("/requests/{run_id}/payments/{payment_id}/return")
async def returned(request: Request, run_id: uuid.UUID, payment_id: uuid.UUID):
    def step(form, who):
        ap.return_payment(
            _ledger(request),
            payment_id,
            code=form.get("code", ""),
            on=_day(form.get("on")) or who["today"],
            by_party=who["party"],
            sender=sender(request),
            run_id=run_id,
        )
        return "ap_returned"

    return await _run_act(request, run_id, step)


@router.get("/requests/{run_id}/file")
def ach_file(request: Request, run_id: uuid.UUID):
    """The issued Nacha file, rebuilt from the vault and checked against the hash of the file
    sent. Every opening of an account number is logged."""
    with team_door(request) as d:
        r = _run_or_404(d, run_id)
        if not d.can("acct.vendor_payments", "E"):
            raise HTTPException(403, "Opening the file needs the right to edit payment requests.")
    try:
        body = ap.ach_file(_ledger(request), run_id)
    except ap.Refused as e:
        raise HTTPException(409, str(e)) from e
    name = f"ach-{r['pay_on']:%Y%m%d}-{r['file_id_modifier']}.txt"
    return Response(
        body,
        media_type="text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


# How the property pays, and each vendor's terms and bank account ----------------------------


@router.get("/settings")
def settings_page(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "payables")
        props = properties(d)
        o = ap.origination(d.session.connection(), props[0]["id"]) if props else None
        accounts = d.rows(
            "SELECT id, name, institution, account_last4 FROM ledger.bank_account "
            "WHERE entity_id = :p AND purpose = 'operating' AND closed_on IS NULL ORDER BY name",
            p=props[0]["id"] if props else None,
        )
        return page(
            request,
            "team/payables_settings.html",
            d,
            **ctx,
            o=o,
            accounts=accounts,
            rail_words=ap.RAIL_WORDS,
            problem=request.query_params.get("problem"),
        )


@router.post("/settings")
async def save_settings(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]["id"]
        party = d.party_id
        try:
            funding = uuid.UUID(form.get("funding_account_id", ""))
        except ValueError:
            return go("/team/payables/settings?problem=settings")

    def clean(k, upper=False):
        v = (form.get(k) or "").strip()
        return (v.upper() if upper else v) or None

    company_id = clean("company_id", True)
    try:
        ap.set_origination(
            _ledger(request),
            property_id=prop,
            rail=form.get("rail", ""),
            funding_account_id=funding,
            odfi_routing=clean("odfi_routing"),
            odfi_name=clean("odfi_name"),
            company_id=company_id.ljust(10) if company_id else None,
            company_name=clean("company_name", True),
            network_customer_ref=clean("network_customer_ref"),
            actor=f"party:{party}",
        )
        ap.set_treasury(
            _ledger(request),
            prop,
            cash_yield_pct=_pct(form.get("cash_yield_pct")) or Decimal("0"),
            card_reward_pct=_pct(form.get("card_reward_pct")) or Decimal("0"),
            actor=f"party:{party}",
        )
    except (ap.Refused, Exception):
        return go("/team/payables/settings?problem=settings")
    return go("/team/payables/settings", "ap_settings")


def _vendor_or_404(d, vendor_id) -> dict:
    if vendor_id not in {v["id"] for v in _vendors(d)}:
        raise HTTPException(404, "No such vendor at your properties.")
    return ap.vendor(d.session.connection(), vendor_id)


@router.get("/vendors/{vendor_id}")
def vendor_banking(request: Request, vendor_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "vendors")
        v = _vendor_or_404(d, vendor_id)
        conn = d.session.connection()
        bank = ap.current_bank(conn, vendor_id)
        history = d.rows(
            "SELECT b.*, f.last4, f.routing FROM payables.vendor_bank b, "
            "LATERAL vault.bank_facts(b.token) f WHERE b.vendor_id = :v ORDER BY b.added_at DESC",
            v=vendor_id,
        )
        names = _names(
            d,
            [h["added_by_party"] for h in history] + [h["verified_by_party"] for h in history],
        )
        bills = d.rows(
            "SELECT b.id, b.number, b.bill_date, b.due_on, b.amount, b.status::text AS status "
            "FROM payables.bill b WHERE b.vendor_id = :v ORDER BY b.bill_date DESC LIMIT 25",
            v=vendor_id,
        )
        return page(
            request,
            "team/payables_vendor.html",
            d,
            **ctx,
            v=v,
            bank=bank,
            state=ap.bank_state(bank, ap.now_utc()),
            history=history,
            names=names,
            bills=bills,
            words=ap.STATUS_WORDS,
            sources=ap.SOURCES,
            contacts=portal.contacts(d.session, vendor_id),
            authorization=d.row(
                "SELECT a.* FROM payables.ach_authorization a WHERE a.bank_id = :b",
                b=bank["id"],
            )
            if bank
            else None,
            problem=request.query_params.get("problem"),
        )


@router.post("/vendors/{vendor_id}/contacts")
async def invite_contact(request: Request, vendor_id: uuid.UUID):
    back = f"/team/payables/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _vendor_or_404(d, vendor_id)
        try:
            with d.session.begin_nested():
                portal.invite_contact(
                    d.session,
                    vendor_id=vendor_id,
                    given_name=form.get("given_name", ""),
                    family_name=form.get("family_name", ""),
                    email=form.get("email", ""),
                    manages_payments=form.get("manages_payments") == "yes",
                    by_party=d.party_id,
                    now=ap.now_utc(),
                    sender=sender(request),
                    base_url=str(request.base_url).rstrip("/"),
                )
        except (portal.Refused, DBAPIError):
            return go(back + "?problem=invite#portal")
    return go(back + "#portal", "ap_invited")


@router.post("/vendors/{vendor_id}/contacts/{contact_id}/end")
async def end_contact(request: Request, vendor_id: uuid.UUID, contact_id: uuid.UUID):
    back = f"/team/payables/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _vendor_or_404(d, vendor_id)
        try:
            with d.session.begin_nested():
                portal.end_contact(
                    d.session, contact_id, why=form.get("why", ""), by_party=d.party_id
                )
        except (portal.Refused, DBAPIError):
            return go(back + "?problem=end#portal")
    return go(back + "#portal", "ap_contact_ended")


@router.post("/vendors/{vendor_id}/terms")
async def save_terms(request: Request, vendor_id: uuid.UUID):
    back = f"/team/payables/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _vendor_or_404(d, vendor_id)
        party = d.party_id
    try:
        ap.set_terms(
            _ledger(request),
            vendor_id,
            net_days=int(form.get("net_days", "30")),
            network_enrolled=form.get("network_enrolled") == "yes",
            discount_pct=_pct(form.get("discount_pct")),
            discount_days=int(form["discount_days"]) if form.get("discount_days") else None,
            accepts_card=form.get("accepts_card") == "yes",
            card_surcharge_pct=_pct(form.get("card_surcharge_pct")) or Decimal("0"),
            actor=f"party:{party}",
        )
    except (ap.Refused, ValueError, DBAPIError):
        return go(back + "?problem=terms")
    return go(back, "ap_terms")


@router.post("/vendors/{vendor_id}/bank")
async def add_bank(request: Request, vendor_id: uuid.UUID):
    back = f"/team/payables/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _vendor_or_404(d, vendor_id)
        props = properties(d)
        party = d.party_id
    try:
        ap.add_bank(
            _ledger(request),
            vendor_id=vendor_id,
            property_id=props[0]["id"],
            routing=form.get("routing", ""),
            account=form.get("account", ""),
            account_type=form.get("account_type", ""),
            holder_name=form.get("holder_name", ""),
            source=form.get("source", ""),
            by_party=party,
            sender=sender(request),
        )
    except (ap.Refused, BankRefused):
        return go(back + "?problem=bank#bank")
    return go(back, "ap_bank_added")


@router.post("/vendors/{vendor_id}/bank/verify")
async def verify_bank(request: Request, vendor_id: uuid.UUID):
    back = f"/team/payables/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _vendor_or_404(d, vendor_id)
        bank = ap.current_bank(d.session.connection(), vendor_id)
        party = d.party_id
    if bank is None:
        return go(back + "?problem=verify")
    try:
        ap.verify_bank(
            _ledger(request),
            bank["id"],
            by_party=party,
            note=form.get("note", ""),
            now=datetime.now(ap.UTC),
        )
    except ap.Refused as e:
        return go(back + "?problem=" + ("same" if "Someone other" in str(e) else "verify"))
    return go(back, "ap_bank_verified")
