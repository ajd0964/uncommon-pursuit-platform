"""What every door shares: the request's database transaction under row-level security, the
sign-in cookie, form protection and the templates (decision 0011).

Every page runs in one database transaction as the doors' role (upp_app) carrying the
caller's sign-in token, so the database alone decides what the caller may see and change.
Ledger postings (a payment, the rent run) run through the platform's unit of work only
after the caller's right to act has been confirmed under that same row-level security."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.agreement.signing import charge_label
from upp.config import SecretMissing, get_secret, is_production
from upp.locale import catalog
from upp.locale import formats as fmt
from upp.locale import preference as language_choice
from upp.locale.catalog import gettext as _
from upp.receivables.methods import in_sentence as method_in_sentence
from upp.receivables.methods import words as method_words
from upp.web import rail

COOKIE = "upp_session"
SCOPE_COOKIE = "upp_scope"
# The language chosen before sign-in (decision 0068). After sign-in the person's own
# recorded choice (locale.preference) governs.
LANG_COOKIE = "upp_lang"
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.add_extension("jinja2.ext.i18n")
templates.env.install_gettext_callables(  # type: ignore[attr-defined]
    catalog.gettext,
    catalog.ngettext,
    newstyle=True,
    pgettext=catalog.pgettext,
    npgettext=catalog.npgettext,
)


# Formatting ---------------------------------------------------------------------------------


def money(value, currency: str = "USD") -> str:
    """Money in the reader's language; English keeps "-$1,234.56" exactly."""
    return fmt.money(value, currency)


def day(value: date | datetime | None, form: str = "long") -> str:
    return fmt.day(value, form)


def clock(value: datetime | None, tz: str | None = None) -> str:
    """A time as a person says it, in the property's zone: "4:30 PM today", "Tuesday 9:00 AM"."""
    if value is None:
        return ""
    zone = ZoneInfo(tz) if tz else None
    local = value.astimezone(zone) if zone else value
    now = datetime.now(zone) if zone else datetime.now(local.tzinfo)
    t = fmt.time_of_day(local)
    delta = (local.date() - now.date()).days
    if delta == 0:
        return _("{time} today").format(time=t)
    if delta == 1:
        return _("{time} tomorrow").format(time=t)
    if delta == -1:
        return _("{time} yesterday").format(time=t)
    if -6 <= delta < 0 or 1 < delta <= 6:
        return _("{weekday} {time}").format(weekday=fmt.weekday(local), time=t)
    return _("{date}, {time}").format(date=fmt.day(local, "short"), time=t)


def greeting(tz: str | None) -> str:
    hour = datetime.now(ZoneInfo(tz) if tz else None).hour
    if hour < 12:
        return _("Good morning")
    if hour < 17:
        return _("Good afternoon")
    return _("Good evening")


def dial(number: str) -> str:
    """A tel: or sms: target from a number as written: digits only, +1 for ten digits."""
    digits = "".join(ch for ch in number if ch.isdigit())
    return f"+1{digits}" if len(digits) == 10 else digits


def qty(value) -> str:
    """A stock quantity without trailing zeros: 12, 2.5, 0.125."""
    v = Decimal(value or 0)
    return f"{v.quantize(Decimal('0.001')).normalize():,f}" if v else "0"


def plainnum(value) -> str:
    """A number as typed back into a form: no grouping, no trailing zeros."""
    v = Decimal(value)
    return f"{v.normalize():f}" if v != v.to_integral_value() else f"{v.to_integral_value():f}"


def zip_self(values) -> list[tuple]:
    """Each value as its own option key and label, for a dropdown of plain choices."""
    return [(v, v) for v in values]


templates.env.filters.update(
    plainnum=plainnum,
    zip_self=zip_self,
    qty=qty,
    money=money,
    day=day,
    clock=clock,
    dial=dial,
    paid_by=method_words,
    paid_by_mid=method_in_sentence,
)
templates.env.globals.update(charge_label=charge_label)
templates.env.globals.update(greeting=greeting)
templates.env.globals.update(rail_tree=rail.build, rail_fold_cookie=rail.FOLD_COOKIE)


def _notify_unread(me) -> int:
    from upp.notify.service import unread_count

    return unread_count(me.session) if me is not None else 0


def _notify_latest(me) -> list:
    from upp.notify.service import inbox

    return inbox(me.session, me.party_id, show="all", limit=8) if me is not None else []


templates.env.globals.update(
    notify_unread=_notify_unread,
    notify_latest=_notify_latest,
    now_utc=lambda: datetime.now(UTC),
)
templates.env.globals.update(
    current_lang=lambda: catalog.current.get(), text_dir=lambda: fmt.direction()
)

# Strings drawn in Python rather than in a template, listed so the catalog's coverage
# counts them with the door that shows them (upp.locale.catalog.door_strings).
PYTHON_STRINGS = (
    "Good morning",
    "Good afternoon",
    "Good evening",
    "{time} today",
    "{time} tomorrow",
    "{time} yesterday",
    "{weekday} {time}",
    "{date}, {time}",
    # Channel and payment-method labels drawn from Python (upp.comms, upp.receivables).
    "Text",
    "Email",
    "Call",
    "Bank transfer (ACH)",
    "Credit card",
    "Debit card",
    "Your language is saved.",
)


# Language ------------------------------------------------------------------------------------

_offered_cache: dict[str, object] = {"at": 0.0, "tags": ["en"]}


def offered_tags(engine: Engine) -> list[str]:
    """The offered languages, re-read at most once a minute."""
    import time as _time

    if _time.monotonic() - _offered_cache["at"] > 60:  # type: ignore[operator]
        with engine.connect() as c:
            _offered_cache["tags"] = [r["tag"] for r in language_choice.offered(c)]
        _offered_cache["at"] = _time.monotonic()
    return _offered_cache["tags"]  # type: ignore[return-value]


def request_language(request: Request) -> str:
    """Before sign-in: the language chosen on this device, else the browser's best offered
    language, else English."""
    tags = offered_tags(request.app.state.engine)
    chosen = request.cookies.get(LANG_COOKIE)
    if chosen in tags:
        return chosen
    return language_choice.negotiate(request.headers.get("accept-language"), tags)


# Secrets and form protection ----------------------------------------------------------------

_DEV_SECRET = "development-only-web-secret-not-for-production"


def web_secret() -> bytes:
    """Signs the form-protection tokens. Production refuses to start without its own."""
    value = get_secret("WEB_SECRET")
    if value is None:
        if is_production():
            raise SecretMissing("UPP_WEB_SECRET is required outside development and test")
        value = _DEV_SECRET
    elif is_production() and (len(value) < 32 or value == _DEV_SECRET):
        raise SecretMissing("UPP_WEB_SECRET must be a secret of 32 characters or more")
    return value.encode()


def csrf_for(token: str) -> str:
    return hmac.new(web_secret(), token.encode(), hashlib.sha256).hexdigest()[:40]


def same_origin(request: Request) -> bool:
    """A form post must come from this site's own pages."""
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return True  # some privacy settings strip both; the form token still protects
    host = request.headers.get("host", "")
    return urlparse(origin).netloc == host


async def form_of(request: Request, door: Door | None = None) -> dict:
    """The posted form, after checking where it came from and, for a signed-in caller, its
    form token."""
    if not same_origin(request):
        raise HTTPException(403, "This form came from another site.")
    form = dict(await request.form())
    if door is not None and not hmac.compare_digest(form.get("csrf", ""), door.csrf):
        raise HTTPException(403, "This page expired. Please go back and try again.")
    return form


# The caller ---------------------------------------------------------------------------------


@dataclass
class Door:
    """The signed-in caller and their transaction."""

    session: Session
    token: str
    party_id: uuid.UUID
    name: str
    given_name: str
    team_properties: list[uuid.UUID]
    # Every property the caller's team role reaches, before the scope narrows
    # team_properties to one asset (decision 0016). None means the portfolio.
    all_properties: list[uuid.UUID] = field(default_factory=list)
    scope: uuid.UUID | None = None
    # What the caller's roles allow (decision 0038). Set by the team door; None elsewhere.
    held: object | None = None

    def can(self, feature: str, right: str = "V") -> bool:
        """Whether the caller's roles hold `right` on `feature`. Any one of several letters
        ("AE") suffices."""
        if self.held is None:
            return True
        got = self.held.rights.get(feature, "")
        return any(r in got for r in right)

    @property
    def is_team(self) -> bool:
        return bool(self.team_properties)

    @property
    def csrf(self) -> str:
        return csrf_for(self.token)

    def rows(self, sql: str, **params):
        return self.session.execute(text(sql), params).mappings().all()

    def row(self, sql: str, **params):
        return self.session.execute(text(sql), params).mappings().one_or_none()

    def value(self, sql: str, **params):
        return self.session.execute(text(sql), params).scalar()


class SignInRequired(Exception):
    pass


@contextmanager
def transaction(
    engine: Engine, role: str, token: str | None = None, channel: str = "browser"
) -> Iterator[Session]:
    """One transaction as `role`, carrying the sign-in token and the channel it arrived on
    (decision 0069: a session resolves only on its own channel). Commits on success."""
    with engine.connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {role}"))
        conn.execute(
            text("SELECT set_config('upp.session', :t, true), set_config('upp.channel', :c, true)"),
            {"t": token or "", "c": channel},
        )
        session = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield session
            session.commit()  # releases the session's savepoint; the block commits
        finally:
            session.close()


@contextmanager
def door(request: Request) -> Iterator[Door]:
    """The signed-in caller's transaction, or SignInRequired."""
    token = request.cookies.get(COOKIE)
    if not token:
        raise SignInRequired
    with transaction(request.app.state.engine, "upp_app", token) as s:
        me = (
            s.execute(
                text(
                    "SELECT p.id, p.given_name, p.family_name, p.preferred_name, "
                    "governance.team_entities() AS team FROM identity.party p "
                    "WHERE p.id = governance.actor_party()"
                )
            )
            .mappings()
            .one_or_none()
        )
        if me is None:
            raise SignInRequired
        mine = language_choice.chosen(s.connection(), me["id"])
        if mine:
            catalog.current.set(mine)
        s.execute(text("SELECT identity.touch_session()"))  # idle limit (decision 0062)
        given = me["preferred_name"] or me["given_name"] or ""
        yield Door(
            session=s,
            token=token,
            party_id=me["id"],
            name=" ".join(x for x in (me["given_name"], me["family_name"]) if x),
            given_name=given,
            team_properties=list(me["team"] or []),
            all_properties=list(me["team"] or []),
        )


def page(request: Request, name: str, d: Door | None = None, **context):
    context.setdefault("flash", FLASHES.get(request.query_params.get("done", "")))
    return templates.TemplateResponse(request, name, {"me": d, **context})


def go(url: str, done: str | None = None) -> RedirectResponse:
    if done:
        # The confirmation goes in the query, ahead of any #fragment, so the page can read it.
        url, hash_, fragment = url.partition("#")
        url += ("&" if "?" in url else "?") + f"done={done}" + hash_ + fragment
    return RedirectResponse(url, status_code=303)


# Confirmations shown after an action. Fixed text, chosen by key, so a link cannot put
# words in the platform's mouth.
FLASHES: dict[str, tuple[str, str]] = {
    "language_saved": ("ok", "Your language is saved."),
    "sent": ("ok", "The lease is on its way. They can sign it from their phone."),
    "sent_all": ("ok", "Every waiting lease is on its way to its residents."),
    "called": ("ok", "Noted. The call is on the record."),
    "emailed": ("ok", "Noted. The email is on the record."),
    "paid": ("ok", "Payment recorded and applied to the oldest charges first."),
    "reported": ("ok", "Request recorded. The response clock has started."),
    "responded": ("ok", "Response recorded."),
    "resolved": ("ok", "Marked resolved. Thank you for closing the loop."),
    "arrived": ("ok", "Arrival recorded. The resident has been answered in person."),
    "noted": ("ok", "Saved to the request."),
    "photo_saved": ("ok", "Photo saved to the request."),
    "photo_refused": (
        "guidance",
        "That file could not be saved. Photos are JPEG, PNG, WebP or HEIC, up to 15 MB.",
    ),
    "reported_some": (
        "guidance",
        "We have your request. One file could not be added: photos are JPEG, PNG, WebP or "
        "HEIC up to 15 MB, voice notes up to 25 MB, three of each.",
    ),
    "details_saved": ("ok", "Thank you. The technician will see this before they arrive."),
    "attached": ("ok", "Saved to your request. The team will see it right away."),
    "attached_some": (
        "guidance",
        "Saved what we could. One file could not be added: photos are JPEG, PNG, WebP or "
        "HEIC up to 15 MB, voice notes up to 25 MB, three of each.",
    ),
    "voice_saved": ("ok", "Voice note saved to the request."),
    "voice_refused": (
        "guidance",
        "That recording could not be saved. Voice notes are WebM, Ogg, MP4, M4A, AAC, MP3 or "
        "WAV, up to 25 MB.",
    ),
    "transcript_saved": ("ok", "Transcript saved beside the recording."),
    "reported_photo_refused": (
        "guidance",
        "Request recorded with its clock. The photo could not be saved: photos are "
        "JPEG, PNG, WebP or HEIC, up to 15 MB.",
    ),
    "report_incomplete": (
        "guidance",
        "Choose what it is and say what you saw. The home site must be one of this community's.",
    ),
    "steps_missing": ("guidance", "A few steps are still open. They are marked below."),
    "walk_marked": ("ok", "Saved to the inspection."),
    "walk_requested": ("ok", "Saved to the inspection, and a request is open with its clock."),
    "walk_done": ("ok", "Inspection complete. Every home site on it has every check."),
    "walk_refused": (
        "guidance",
        "A note needs its words and a photo (JPEG, PNG, WebP or HEIC, up to 15 MB), and "
        "goes to the office or becomes a request.",
    ),
    "punch_marked": ("ok", "Saved to the punch list."),
    "punch_complete": ("ok", "Punch list 100% complete. The keys can be handed over."),
    "keys_handed": ("ok", "Keys handed over. The move-in is recorded."),
    "keys_refused": (
        "guidance",
        "Keys are handed over only when every item on the punch list is done.",
    ),
    "recovery_opened": ("ok", "Recovery opened. Start by acknowledging, without defense."),
    "recovery_step": ("ok", "Recorded. The next step is open."),
    "recovery_complete": ("ok", "Recovery complete, confirmed in the resident's own words."),
    "recovery_incomplete": (
        "guidance",
        "This step needs its words: name what went wrong, the time it will be done, or the "
        "resident's confirmation.",
    ),
    "gesture_incomplete": (
        "guidance",
        "Choose the gesture and its amount. Above your guideline, write the judgment behind "
        "it; it goes to the daily log.",
    ),
    "legal_opened": ("ok", "Notice recorded. The household shows its eviction status."),
    "legal_step": ("ok", "Step recorded on the matter."),
    "legal_closed": ("ok", "Matter closed with its outcome. The status is cleared."),
    "legal_incomplete": ("guidance", "Choose the reason or step and the day it happened."),
    "legal_future": ("guidance", "Only a hearing can be dated in the future."),
    "legal_order": (
        "guidance",
        "That day is before the step already recorded. Record steps in the order they happened.",
    ),
    "legal_exists": ("guidance", "This lease already has an open matter. Record its next step."),
    "legal_none": ("guidance", "There is no open matter on this lease. Record the notice first."),
    "collect_probable": (
        "ok",
        "Assessed as probable of collection. Lease income held back is recognized.",
    ),
    "collect_not_probable": (
        "ok",
        "Assessed as not probable of collection. Its lease income now waits for the cash.",
    ),
    "written_off": ("ok", "Written off, with the reason on the record."),
    "deposit_received": ("ok", "Security deposit received into the trust account."),
    "promise_recorded": (
        "ok",
        "Promise recorded. It shows as kept once payments reach the amount by the day promised.",
    ),
    "promise_withdrawn": ("ok", "Promise withdrawn, with its reason on the record."),
    "promise_incomplete": (
        "guidance",
        "A promise needs its amount, the day it will be paid by, and how it was made.",
    ),
    "promise_window": (
        "guidance",
        "The day promised is today or within the next 45 days.",
    ),
    "promise_withdraw_why": ("guidance", "Say why the promise is withdrawn."),
    "equipment_added": ("ok", "Added to the equipment register."),
    "equipment_retired": ("ok", "Retired. It stays on the register with its reason."),
    "plan_filed": ("ok", "Site plan filed. Place each home site on it with a tap."),
    "site_placed": ("ok", "Placed on the site map."),
    "vendor_added": ("ok", "Vendor added to the register."),
    "order_drafted": ("ok", "The order is saved as a draft. Submit it to set its approval."),
    "order_submitted": ("ok", "The order is waiting for approval. Nothing is bought until then."),
    "order_approved": ("ok", "The order is approved. Mark it ordered when it goes to the vendor."),
    "order_declined": ("ok", "The order is declined, with the reason on it."),
    "order_placed": ("ok", "The order is placed with the vendor."),
    "order_cancelled": ("ok", "The order is cancelled, with the reason on it."),
    "order_received": ("ok", "What arrived is in stock and on the books."),
    "invoice_matched": (
        "ok",
        "The invoice matches what was received. It goes to accounts payable for approval.",
    ),
    "invoice_variance": (
        "guidance",
        "The invoice differs from what was received. It is with accounting and waits for "
        "the difference to be accepted.",
    ),
    "invoice_accepted": (
        "ok",
        "The difference is accepted. The invoice goes to accounts payable for approval.",
    ),
    "part_added": ("ok", "The part is in the catalog."),
    "stockroom_added": ("ok", "The stockroom is added."),
    "levels_saved": ("ok", "The bin's levels are saved."),
    "count_saved": ("ok", "The count is recorded and the books follow it."),
    "count_matches": ("ok", "The count matches what is on hand. Nothing changed."),
    "parts_moved": ("ok", "The parts are moved."),
    "parts_issued": ("ok", "The parts are on the request and costed to it."),
    "parts_returned": ("ok", "The parts are back in stock."),
    "parts_short": ("guidance", "There are not that many on hand. Nothing was taken."),
    "parts_return_refused": ("guidance", "No more can come back than went out to this request."),
    "sign_in_released": ("ok", "The sign-in lock is released. They can sign in now."),
    "second_step_reset": (
        "ok",
        "Their second step is reset. They set it up again the next time they sign in.",
    ),
    "setup_expired": ("guidance", "Setting up took longer than ten minutes. Please sign in again."),
    "passkey_added": ("ok", "Your passkey is added. Next time, sign in with one touch."),
    "passkey_removed": ("ok", "That passkey is removed and can no longer sign you in."),
    "codes_issued": ("ok", "New recovery codes are ready. The old ones no longer work."),
    "sessions_ended": ("ok", "You are signed out everywhere else."),
    "pm_generated": ("ok", "Preventive work that has come due is open in the Service queue."),
    "pm_none_due": ("ok", "Nothing new has come due. Open work stays where it is."),
    "pm_template_added": ("ok", "Template saved. Apply it from any piece of that kind."),
    "pm_plan_added": ("ok", "Plan saved. Its work opens as it comes due."),
    "pm_plan_retired": ("ok", "Plan retired. Work already done stays on the record."),
    "pm_skipped": ("ok", "Skipped. The reason is on the request's history."),
    "pm_checked": ("ok", "Step marked."),
    "check_refused": (
        "guidance",
        "This step needs what it asks for: a reading, a photo when it is OK, or a few words "
        "when it needs attention or failed.",
    ),
    "reading_saved": ("ok", "Meter reading saved."),
    "equipment_updated": ("ok", "Saved to the equipment record."),
    "vendor_updated": ("ok", "Saved to the vendor's record."),
    "vendor_retired": (
        "ok",
        "Retired. The vendor stays on the register with its reason and its work.",
    ),
    "billed": ("ok", "Rent is billed for the month."),
    "profile_saved": ("ok", "The community's details are saved."),
    "signed_out": ("ok", "You are signed out."),
    "token_revoked": ("ok", "Token revoked. Calls with it are refused from now on."),
    "thanks_paid": ("ok", "Thank you. Your payment is recorded."),
    "card_declined": (
        "guidance",
        "Your card was not accepted. Please try another card or a bank transfer.",
    ),
    "nothing_due": ("guidance", "There is nothing to pay right now."),
    "card_removed": ("ok", "That card is no longer saved."),
    "role_created": ("ok", "Role created. Set what it can do; its dashboard follows."),
    "role_saved": ("ok", "Saved. Everyone holding this role sees the change on their next page."),
    "role_retired": ("ok", "Role retired with its reason. People holding it lose its rights."),
    "role_incomplete": (
        "guidance",
        "A role needs a name of up to 60 characters, a door and a scope.",
    ),
    "role_retire_why": ("guidance", "Say why the role is retired."),
}
