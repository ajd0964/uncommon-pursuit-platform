"""The resident portal (F03.04): the resident's own home, in as few steps as possible.

Paying and asking for service are each two taps from the home screen (D16 §05, F01.11).
The resident never sees the back end: no work order numbers, no ledger codes, no account
references (D16 §03 Rule 1). Words follow The Register (D15 v80): home site, not lot;
service request, not work order; open balance, never past due."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import text

from upp.agreement.signing import (
    ELECTRONIC_RECORDS_DISCLOSURE,
    SigningRefused,
    sign_lease,
    signing_packet,
)
from upp.comms.service import CHANNELS as COMM_CHANNELS
from upp.comms.service import Refused, preferences, set_preference
from upp.config import environment
from upp.locale import catalog
from upp.locale import preference as language_choice
from upp.notify import events
from upp.payments.service import CARD_METHODS, CardsUnavailable, charge_card
from upp.payments.vault import CardRefused, remove, saved_cards, tokenize
from upp.receivables.methods import PREFERRED as PAY_ONLINE
from upp.receivables.service import record_payment
from upp.service.access import (
    ENTRY,
    WINDOWS,
    AccessRefused,
    access_now,
    add_resident_photo,
    rating_link,
    set_access,
)
from upp.service.access import photos as issue_photos
from upp.service.service import report_issue
from upp.service.voice import VoiceRefused, add_voice, seconds_of
from upp.service.voice import notes as voice_notes
from upp.survey.service import my_open as open_surveys
from upp.web.core import Door, door, form_of, go, page

router = APIRouter()

# What a resident can ask for, in their words, not ours.
ASKS = [
    ("routine_maintenance", "Something needs fixing", "Our team responds within four hours"),
    (
        "emergency_maintenance",
        "Something urgent",
        "Water, gas, electrical or safety. We are on site within the hour",
    ),
    ("resident_inquiry", "A question", "For the community office"),
    ("noise_neighbor", "A neighbor concern", "Handled personally and privately"),
]

STATUS = {
    "open": "Received",
    "responded": "In progress",
    "resolved": "Resolved",
    "closed": "Resolved",
    "cancelled": "Withdrawn",
}


def demo_payments() -> bool:
    """No card or bank rail is connected yet (each needs its own D16 §03 evaluation), so
    payments in the portal are demonstration entries, offered only outside production."""
    return environment() in ("development", "test")


class resident_door:
    def __init__(self, request: Request):
        self.request = request

    def __enter__(self) -> Door:
        self.cm = door(self.request)
        d = self.cm.__enter__()
        if d.is_team:
            self.cm.__exit__(None, None, None)
            raise HTTPException(303, headers={"Location": "/team"})
        if not my_home(d) and d.value("SELECT count(*) FROM payables.my_vendors()"):
            self.cm.__exit__(None, None, None)
            raise HTTPException(303, headers={"Location": "/vendor"})
        return d

    def __exit__(self, *exc):
        return self.cm.__exit__(*exc)


def my_home(d: Door) -> dict | None:
    rows = d.rows("SELECT * FROM agreement.my_homes()")
    return dict(rows[0]) if rows else None


def my_requests(d: Door, limit: int = 20) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT i.id, i.summary, i.category, i.status, i.reported_at, i.response_due, "
            "i.responded_at, i.resolved_at, (SELECT u.note FROM service.my_updates() u "
            " WHERE u.issue_id = i.id ORDER BY u.at DESC LIMIT 1) AS latest "
            "FROM service.service_issue i WHERE i.party_id = :p "
            "ORDER BY i.status IN ('resolved', 'closed', 'cancelled'), i.reported_at DESC "
            "LIMIT :n",
            p=d.party_id,
            n=limit,
        )
    ]


def next_due(d: Door, agreement_id: uuid.UUID):
    return d.row(
        "SELECT due_on, sum(open_amount) AS amount FROM ledger.open_charge "
        "WHERE agreement_id = :a AND open_amount > 0 GROUP BY due_on ORDER BY due_on LIMIT 1",
        a=agreement_id,
    )


def _ctx(d: Door, nav: str) -> dict:
    home = my_home(d)
    return {"home": home, "nav": nav, "tz": home["time_zone"] if home else None}


@router.get("/")
def home(request: Request):
    with door(request) as d:
        if d.is_team:
            return go("/team")
        ctx = _ctx(d, "home")
        if not ctx["home"] and d.value("SELECT count(*) FROM payables.my_vendors()"):
            return go("/vendor")
        due = next_due(d, ctx["home"]["agreement_id"]) if ctx["home"] else None
        return page(
            request,
            "resident/home.html",
            d,
            **ctx,
            due=due,
            requests=[r for r in my_requests(d, 3) if r["status"] in ("open", "responded")],
            surveys=open_surveys(d.session, d.party_id, datetime.now(ZoneInfo(ctx["tz"])).date())
            if ctx["tz"]
            else [],
        )


# Pay ---------------------------------------------------------------------------------------


@router.get("/pay")
def pay(request: Request):
    with resident_door(request) as d:
        return _pay_page(request, d)


def _pay_page(request: Request, d, problem: str | None = None, chosen: str | None = None):
    ctx = _ctx(d, "pay")
    due = next_due(d, ctx["home"]["agreement_id"]) if ctx["home"] else None
    return page(
        request,
        "resident/pay.html",
        d,
        **ctx,
        due=due,
        demo=demo_payments(),
        ways=PAY_ONLINE,
        cards=saved_cards(d.session.connection(), d.party_id),
        problem=problem,
        chosen=chosen,
    )


def _exp(value: str) -> tuple[int, int]:
    """MM/YY or MM/YYYY as month and year; (0, 0) if it cannot be read."""
    month, _, year = (value or "").replace(" ", "").partition("/")
    if not (month.isdigit() and year.isdigit()):
        return 0, 0
    return int(month), int(year)


@router.post("/pay")
async def pay_submit(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home_ = my_home(d)
        if home_ is None or not demo_payments():
            raise HTTPException(404)
        try:
            amount = Decimal(form.get("amount", "0")).quantize(Decimal("0.01"))
        except InvalidOperation:
            amount = Decimal(0)
        if amount <= 0:
            return go("/pay", "nothing_due")
        method = form.get("method", "ach")
        if method not in dict(PAY_ONLINE):
            method = "ach"
        today = datetime.now(ZoneInfo(home_["time_zone"])).date()
        mine = {c["token"] for c in saved_cards(d.session.connection(), d.party_id)}
    if method in CARD_METHODS:
        # Cards go through our own card processing (decisions 0033, 0034): the number is
        # sealed in the vault and only its token travels; authorized, captured into card
        # clearing, settled later. The simulated processor stands in for the sponsor bank.
        saved = form.get("card") or "new"
        try:
            if saved != "new":
                if saved not in mine:
                    raise CardRefused("Please choose one of your saved cards.")
                token = saved
            else:
                month, year = _exp(form.get("exp", ""))
                token = tokenize(
                    request.app.state.ledger,
                    party_id=d.party_id,
                    pan=form.get("card_number", ""),
                    exp_month=month,
                    exp_year=year,
                    cvc=(form.get("cvc") or "").strip(),
                    funding="debit" if method == "debit_card" else "credit",
                    today=today,
                    save=form.get("save") == "yes",
                )
            result = charge_card(
                request.app.state.ledger,
                home_["agreement_id"],
                amount=amount,
                token=token,
                method=method,
                received_on=today,
                party_id=d.party_id,
            )
        except CardRefused as refused:
            with resident_door(request) as d:
                return _pay_page(request, d, str(refused), method)
        except CardsUnavailable:
            with resident_door(request) as d:
                return _pay_page(
                    request,
                    d,
                    "Card payments are not open at your community yet. Bank transfer works today.",
                    "ach",
                )
        if result.status != "captured":
            with resident_door(request) as d:
                return _pay_page(
                    request,
                    d,
                    "Your card was not accepted. Please try another card or a bank transfer.",
                    method,
                )
        return go("/", "thanks_paid")
    # The resident's own agreement is confirmed above under row-level security; the bank
    # account it pays into is the community's, which the resident cannot read.
    with request.app.state.ledger.connect() as c:
        bank = c.execute(
            text(
                "SELECT b.id FROM ledger.bank_account b JOIN agreement.agreement a "
                "ON a.issuing_entity_id = b.entity_id WHERE a.id = :a "
                "AND b.purpose = 'operating' AND b.closed_on IS NULL LIMIT 1"
            ),
            {"a": home_["agreement_id"]},
        ).scalar()
    if bank is None:
        # A resident never hears that a system is missing (D16 §03 Rule 3); the team does.
        return go("/", "nothing_due")
    record_payment(
        request.app.state.ledger,
        home_["agreement_id"],
        amount=amount,
        method=method,
        received_on=today,
        bank_account_id=bank,
        party_id=d.party_id,
        reference="Demonstration payment: no money moved",
    )
    payer, agreement_id = d.party_id, home_["agreement_id"]
    events.after(
        request,
        lambda s: events.payment_received(
            s, events.sender_of(request), agreement_id, amount, payer=payer
        ),
    )
    return go("/", "thanks_paid")


@router.post("/pay/cards/{token}/remove")
async def remove_card(request: Request, token: str):
    with resident_door(request) as d:
        await form_of(request, d)
        party = d.party_id
    remove(request.app.state.ledger, token, party)
    return go("/pay", "card_removed")


# Requests ----------------------------------------------------------------------------------


@router.get("/requests")
def requests(request: Request):
    with resident_door(request) as d:
        return page(
            request,
            "resident/requests.html",
            d,
            **_ctx(d, "requests"),
            requests=my_requests(d),
            status=STATUS,
        )


@router.get("/requests/new")
def new_request(request: Request, kind: str = "routine_maintenance"):
    with resident_door(request) as d:
        return page(
            request,
            "resident/request_new.html",
            d,
            **_ctx(d, "requests"),
            asks=ASKS,
            kind=kind if kind in {a[0] for a in ASKS} else "routine_maintenance",
            entry_words=ENTRY,
            window_words=WINDOWS,
            acc=None,
        )


@router.post("/requests/new")
async def new_request_submit(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home_ = my_home(d)
        words = (form.get("their_words") or "").strip()
        kind = form.get("kind")
        if home_ is None or kind not in {a[0] for a in ASKS}:
            raise HTTPException(400)
        raw_first = await request.form()
        spoke = any(not isinstance(up, str) and up.filename for up in raw_first.getlist("voice"))
        if not words and not spoke:
            return page(
                request,
                "resident/request_new.html",
                d,
                **_ctx(d, "requests"),
                asks=ASKS,
                kind=kind,
                problem="words",
                entry_words=ENTRY,
                window_words=WINDOWS,
                acc=None,
            )
        # A resident may speak instead of type (decision 0051): the voice note carries their
        # words, and its transcript appears beside it.
        first = words.splitlines()[0].strip() if words else ""
        if not first:
            first = "Voice note: " + next(a[1] for a in ASKS if a[0] == kind).lower()
        issue = report_issue(
            d.session,
            property_id=home_["property_id"],
            category=kind,
            channel="portal",
            summary=first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "...",
            their_words=words or None,
            party_id=d.party_id,
            agreement_id=home_["agreement_id"],
            actor=f"party:{d.party_id}",
        )
        events.service_received(d.session, events.sender_of(request), issue.id)
        # How to come in and when, and any photos (decision 0051). A refused photo never
        # loses the request: it is already recorded, and the resident is told on its page.
        raw = await request.form()
        flash = "reported"
        try:
            if form.get("entry"):
                set_access(
                    d.session,
                    issue.id,
                    entry=form["entry"],
                    windows=raw.getlist("windows"),
                    pets=form.get("pets"),
                    note=form.get("note"),
                    by_party=d.party_id,
                )
        except AccessRefused:
            flash = "reported_some"
        if not await _attach(d, issue.id, raw):
            flash = "reported_some"
    return go(f"/requests/{issue.id}", flash)


async def _attach(d: Door, issue_id: uuid.UUID, raw) -> bool:
    """Save the photos and voice notes a resident sent with a request. Each is saved on its
    own, so one refused file never loses the others or the request. False if any was
    refused."""
    ok = True
    for up in raw.getlist("photos"):
        if isinstance(up, str) or not up.filename:
            continue
        try:
            with d.session.begin_nested():
                add_resident_photo(
                    d.session,
                    issue_id,
                    content=await up.read(),
                    media_type=(up.content_type or "").lower(),
                    by_party=d.party_id,
                )
        except AccessRefused:
            ok = False
    for up in raw.getlist("voice"):
        if isinstance(up, str) or not up.filename:
            continue
        try:
            with d.session.begin_nested():
                add_voice(
                    d.session,
                    issue_id,
                    content=await up.read(),
                    media_type=up.content_type or "",
                    by_party=d.party_id,
                    seconds=seconds_of(raw.get("voice_seconds")),
                    resident=True,
                )
        except VoiceRefused:
            ok = False
    return ok


@router.get("/requests/{issue_id}")
def request_detail(request: Request, issue_id: uuid.UUID):
    with resident_door(request) as d:
        r = next((x for x in my_requests(d, 200) if x["id"] == issue_id), None)
        if r is None:
            raise HTTPException(404)
        full = d.row("SELECT their_words FROM service.service_issue WHERE id = :i", i=issue_id)
        ctx = _ctx(d, "requests")
        today = datetime.now(ZoneInfo(ctx["tz"])).date()
        return page(
            request,
            "resident/request.html",
            d,
            **ctx,
            r=r,
            words=full["their_words"] if full else None,
            status=STATUS,
            acc=access_now(d.session, issue_id),
            pics=[p for p in issue_photos(d.session, issue_id) if p["by_party"] == d.party_id],
            rate=rating_link(d.session, issue_id, d.party_id, today),
            voices=voice_notes(d.session, issue_id),
        )


@router.post("/requests/{issue_id}/attach")
async def request_attach(request: Request, issue_id: uuid.UUID):
    with resident_door(request) as d:
        await form_of(request, d)
        r = next((x for x in my_requests(d, 200) if x["id"] == issue_id), None)
        if r is None or r["status"] not in ("open", "responded"):
            raise HTTPException(404)
        ok = await _attach(d, issue_id, await request.form())
    return go(f"/requests/{issue_id}", "attached" if ok else "attached_some")


@router.get("/requests/{issue_id}/details")
def request_details(request: Request, issue_id: uuid.UUID):
    with resident_door(request) as d:
        r = next((x for x in my_requests(d, 200) if x["id"] == issue_id), None)
        if r is None or r["status"] not in ("open", "responded"):
            raise HTTPException(404)
        return page(
            request,
            "resident/request_details.html",
            d,
            **_ctx(d, "requests"),
            r=r,
            acc=access_now(d.session, issue_id),
            entry_words=ENTRY,
            window_words=WINDOWS,
        )


@router.post("/requests/{issue_id}/details")
async def request_details_save(request: Request, issue_id: uuid.UUID):
    with resident_door(request) as d:
        form = await form_of(request, d)
        r = next((x for x in my_requests(d, 200) if x["id"] == issue_id), None)
        if r is None or r["status"] not in ("open", "responded"):
            raise HTTPException(404)
        raw = await request.form()
        try:
            set_access(
                d.session,
                issue_id,
                entry=form.get("entry", ""),
                windows=raw.getlist("windows"),
                pets=form.get("pets"),
                note=form.get("note"),
                by_party=d.party_id,
            )
        except AccessRefused as e:
            resp = page(
                request,
                "resident/request_details.html",
                d,
                **_ctx(d, "requests"),
                r=r,
                acc=access_now(d.session, issue_id),
                entry_words=ENTRY,
                window_words=WINDOWS,
                problem=str(e),
            )
            resp.status_code = 422
            return resp
    return go(f"/requests/{issue_id}", "details_saved")


@router.get("/request-voice/{voice_id}")
def my_voice(request: Request, voice_id: uuid.UUID):
    with resident_door(request) as d:
        v = d.row(
            "SELECT v.media_type, v.content FROM service.issue_voice v "
            "JOIN service.service_issue i ON i.id = v.issue_id "
            "WHERE v.id = :v AND i.party_id = :p",
            v=voice_id,
            p=d.party_id,
        )
        if v is None:
            raise HTTPException(404)
        return Response(
            bytes(v["content"]),
            media_type=v["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


@router.get("/request-photos/{photo_id}")
def my_photo(request: Request, photo_id: uuid.UUID):
    with resident_door(request) as d:
        p = d.row(
            "SELECT ph.media_type, ph.content FROM service.issue_photo ph "
            "JOIN service.service_issue i ON i.id = ph.issue_id "
            "WHERE ph.id = :ph AND i.party_id = :p AND ph.by_party = :p",
            ph=photo_id,
            p=d.party_id,
        )
        if p is None:
            raise HTTPException(404)
        return Response(
            bytes(p["content"]),
            media_type=p["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


# Account ------------------------------------------------------------------------------------


@router.get("/account")
def account(request: Request):
    with resident_door(request) as d:
        ctx = _ctx(d, "account")
        activity = []
        if ctx["home"]:
            activity = d.rows(
                "SELECT * FROM ("
                " SELECT 'charge' AS kind, code, description AS what, amount, due_on AS on_date, "
                "        created_at FROM ledger.charge WHERE agreement_id = :a "
                " UNION ALL SELECT 'payment', NULL, 'Payment received', amount, received_on, "
                "        created_at FROM ledger.payment WHERE agreement_id = :a"
                ") x ORDER BY on_date DESC, created_at DESC LIMIT 24",
                a=ctx["home"]["agreement_id"],
            )
        carried = None
        if ctx["home"]:
            # What was owed (or in credit) when the account came to the platform: the balance
            # less everything charged and paid since. The resident sees it as one line.
            totals = d.row(
                "SELECT (SELECT coalesce(sum(amount), 0) FROM ledger.charge "
                "        WHERE agreement_id = :a) AS charged, "
                "       (SELECT coalesce(sum(amount), 0) FROM ledger.payment "
                "        WHERE agreement_id = :a) AS paid",
                a=ctx["home"]["agreement_id"],
            )
            carried = ctx["home"]["balance"] - totals["charged"] + totals["paid"]
        reach = preferences(d.session, [d.party_id])[d.party_id]
        return page(
            request,
            "resident/account.html",
            d,
            **ctx,
            activity=activity,
            carried=carried,
            reach=reach,
            reach_channels=COMM_CHANNELS,
            languages=language_choice.offered(d.session.connection()),
            known_langs=language_choice.known(d.session.connection()),
            my_langs=language_choice.languages(d.session.connection(), d.party_id),
        )


@router.post("/account/language")
async def account_language(request: Request):
    """The resident chooses the language of their door and their messages (decision 0068).
    Their own choice, recorded as theirs; nothing else reads it."""
    with resident_door(request) as d:
        form = await form_of(request, d)
        tag = form.get("language", "")
        if tag in {lang["tag"] for lang in language_choice.offered(d.session.connection())}:
            language_choice.choose(d.session.connection(), d.party_id, tag, "self")
            catalog.current.set(tag)
    return go("/account#language", "language_saved")


@router.post("/account/languages")
async def account_languages(request: Request):
    """The resident records a primary and a second language (decision 0068). Either may be a
    language not yet offered; the door uses the first of the two that is."""
    with resident_door(request) as d:
        form = await form_of(request, d)
        conn = d.session.connection()
        tags = {lang["tag"] for lang in language_choice.known(conn)}
        primary = form.get("primary", "")
        secondary = form.get("secondary", "") or None
        if primary in tags and (secondary is None or secondary in tags):
            language_choice.choose(conn, d.party_id, primary, "self", secondary)
            catalog.current.set(language_choice.chosen(conn, d.party_id) or catalog.SOURCE_LANGUAGE)
    return go("/account#language", "language_saved")


@router.post("/account/reach")
async def account_reach(request: Request):
    """A resident opts in or out of one kind of message on one channel (decision 0032)."""
    with resident_door(request) as d:
        form = await form_of(request, d)
        try:
            with d.session.begin_nested():
                set_preference(
                    d.session,
                    d.party_id,
                    form.get("purpose", ""),
                    form.get("channel", ""),
                    form.get("allowed") == "yes",
                    "Chose it in the resident portal",
                )
        except Refused:
            return go("/account")
    return go("/account#reach", "reach_saved")


# The lease ------------------------------------------------------------------------------------


@router.get("/lease")
def lease(request: Request):
    with resident_door(request) as d:
        ctx = _ctx(d, "home")
        if ctx["home"] is None:
            return go("/")
        packet = signing_packet(d.session, ctx["home"]["agreement_id"])
        if packet is None:
            return go("/")
        return page(
            request,
            "resident/lease.html",
            d,
            **ctx,
            packet=packet,
            document=packet["content"].decode("utf-8"),
            disclosure=ELECTRONIC_RECORDS_DISCLOSURE,
            waiting=ctx["home"]["awaiting_my_signature"],
        )


@router.post("/lease")
async def lease_sign(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home_ = my_home(d)
        if home_ is None:
            return go("/")
        try:
            with d.session.begin_nested():
                result = sign_lease(
                    d.session,
                    home_["agreement_id"],
                    typed_name=form.get("typed_name", ""),
                    shown_sha256=form.get("sha256", ""),
                    agreed_to_electronic_records=form.get("agree") == "yes",
                    device={
                        "ip": request.client.host if request.client else None,
                        "user_agent": request.headers.get("user-agent", "")[:300],
                    },
                )
        except SigningRefused as refused:
            packet = signing_packet(d.session, home_["agreement_id"])
            return page(
                request,
                "resident/lease.html",
                d,
                **_ctx(d, "home"),
                packet=packet,
                document=packet["content"].decode("utf-8") if packet else "",
                disclosure=ELECTRONIC_RECORDS_DISCLOSURE,
                waiting=True,
                problem=str(refused),
                typed=form.get("typed_name", ""),
            )
        events.lease_signed(d.session, events.sender_of(request), home_["agreement_id"])
        return page(
            request,
            "resident/signed.html",
            d,
            **_ctx(d, "home"),
            activated=result.activated,
        )


@router.get("/lease/document", response_class=HTMLResponse)
def lease_document(request: Request):
    """The signed lease on its own, for printing or saving."""
    with resident_door(request) as d:
        home_ = my_home(d)
        packet = signing_packet(d.session, home_["agreement_id"]) if home_ else None
        if packet is None:
            raise HTTPException(404)
        return page(
            request,
            "resident/lease_print.html",
            d,
            document=packet["content"].decode("utf-8"),
            packet=packet,
        )
