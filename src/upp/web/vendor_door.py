"""The vendor door (decision 0066): a vendor's own people see where each invoice stands and
set up direct deposit, so no check is written. Every read goes through the payables.portal_*
functions, which return only the signed-in contact's own vendor; the bank account goes into
the vault and then waits for our call-back and the 72-hour hold (decision 0050)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import DBAPIError

from upp.payables import portal
from upp.web.core import FLASHES, door, form_of, go, page, transaction
from upp.web.team_comms import sender

router = APIRouter()

FLASHES.update(
    {
        "vp_bank": (
            "ok",
            "Thank you. We will call you at the number we have on file to confirm the account "
            "before we use it.",
        ),
        "welcome": ("ok", "You're set. Sign in with your email and password."),
    }
)


class vendor_door:
    """The signed-in caller, who must act for at least one vendor."""

    def __init__(self, request: Request):
        self.request = request

    def __enter__(self):
        self.cm = door(self.request)
        d = self.cm.__enter__()
        vendors = [dict(r) for r in d.rows("SELECT * FROM payables.my_vendors()")]
        if not vendors:
            self.cm.__exit__(None, None, None)
            raise HTTPException(303, headers={"Location": "/"})
        want = self.request.query_params.get("v")
        current = next((v for v in vendors if str(v["vendor_id"]) == want), vendors[0])
        return d, vendors, current

    def __exit__(self, *exc):
        return self.cm.__exit__(*exc)


def _now() -> datetime:
    return datetime.now(UTC)


@router.get("/vendor")
def vendor_home(request: Request):
    with vendor_door(request) as (d, vendors, v):
        bank = d.row("SELECT * FROM payables.portal_bank(:v)", v=v["vendor_id"])
        bills = d.rows("SELECT * FROM payables.portal_bills(:v)", v=v["vendor_id"])
        payments = d.rows("SELECT * FROM payables.portal_payments(:v)", v=v["vendor_id"])
        open_bills = [b for b in bills if b["status"] != "paid"]
        return page(
            request,
            "vendor/home.html",
            d,
            v=v,
            vendors=vendors,
            nav="home",
            bank=bank,
            state=portal.bank_state(bank, _now()),
            open_bills=open_bills,
            paid_bills=[b for b in bills if b["status"] == "paid"][:10],
            owed=sum((b["amount"] for b in open_bills), 0),
            payments=payments,
            stage=portal.STAGE_FOR_VENDOR,
        )


@router.get("/vendor/direct-deposit")
def direct_deposit(request: Request):
    with vendor_door(request) as (d, vendors, v):
        bank = d.row("SELECT * FROM payables.portal_bank(:v)", v=v["vendor_id"])
        payer = portal.payer_name(d.session.connection(), v["property_id"])
        return page(
            request,
            "vendor/direct_deposit.html",
            d,
            v=v,
            vendors=vendors,
            nav="deposit",
            bank=bank,
            state=portal.bank_state(bank, _now()),
            wording=portal.authorization_words(payer, v["name"]),
            problem=request.query_params.get("problem"),
        )


@router.post("/vendor/direct-deposit")
async def direct_deposit_submit(request: Request):
    with vendor_door(request) as (d, vendors, v):
        form = await form_of(request, d)
        party = d.party_id
    back = f"/vendor/direct-deposit?v={v['vendor_id']}"
    try:
        portal.set_up_payment(
            request.app.state.ledger,
            vendor=v,
            contact_party=party,
            routing=form.get("routing", ""),
            account=form.get("account", ""),
            account_confirm=form.get("account_confirm", ""),
            account_type=form.get("account_type", ""),
            holder_name=form.get("holder_name", ""),
            agreed=form.get("agree") == "yes",
            from_address=request.client.host if request.client else None,
            sender=sender(request),
        )
    except portal.Refused as e:
        why = str(e)
        code = (
            "match"
            if "do not match" in why
            else "agree"
            if "Agree" in why
            else "manage"
            if "manages payments" in why
            else "bank"
        )
        return go(back + f"&problem={code}")
    return go(f"/vendor?v={v['vendor_id']}", "vp_bank")


# The invitation link: no session yet, so it runs as the sign-in role. -----------------------


@router.get("/welcome/{token}")
def welcome(request: Request, token: str):
    with transaction(request.app.state.engine, "upp_auth") as s:
        inv = portal.invitation(s, token, _now())
    return page(
        request,
        "vendor/welcome.html",
        None,
        step="password" if inv else "gone",
        login=inv["login"] if inv else None,
        door=inv["door"] if inv else None,
        token=token,
    )


@router.post("/welcome/{token}")
async def welcome_password(request: Request, token: str):
    form = await form_of(request)
    if (form.get("password") or "") != (form.get("password_again") or ""):
        return page(
            request, "vendor/welcome.html", None, step="password", token=token, problem="match"
        )
    try:
        with transaction(request.app.state.engine, "upp_auth") as s:
            inv = portal.invitation(s, token, _now()) or {}
            login, door = inv.get("login"), inv.get("door")
            account, auth_id, secret = portal.set_password(
                s, token, form.get("password") or "", _now()
            )
    except portal.Refused as e:
        gone = "expired" in str(e)
        return page(
            request,
            "vendor/welcome.html",
            None,
            step="gone" if gone else "password",
            token=token,
            problem=None if gone else "short",
            min_password=portal.MIN_PASSWORD,
        )
    if auth_id is None:
        return go("/sign-in", "welcome")
    from base64 import b32encode

    from upp.identity.secrets import provisioning_uri

    key = b32encode(secret).decode().rstrip("=")
    return page(
        request,
        "vendor/welcome.html",
        None,
        step="code",
        token=token,
        auth_id=auth_id,
        door=door,
        key=" ".join(key[i : i + 4] for i in range(0, len(key), 4)),
        uri=provisioning_uri(secret, login or ""),
    )


@router.post("/welcome/{token}/code")
async def welcome_code(request: Request, token: str):
    form = await form_of(request)
    try:
        auth_id = uuid.UUID(form.get("auth_id", ""))
    except ValueError:
        return page(request, "vendor/welcome.html", None, step="gone", token=token)
    try:
        with transaction(request.app.state.engine, "upp_auth") as s:
            ok = portal.confirm_authenticator(s, token, auth_id, form.get("code", ""), _now())
    except (portal.Refused, DBAPIError):
        return page(request, "vendor/welcome.html", None, step="gone", token=token)
    if not ok:
        return page(
            request,
            "vendor/welcome.html",
            None,
            step="code",
            token=token,
            auth_id=auth_id,
            problem="code",
            key=form.get("key", ""),
            uri=form.get("uri", ""),
        )
    return go("/sign-in", "welcome")
