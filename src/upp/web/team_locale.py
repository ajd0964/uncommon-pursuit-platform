"""Currencies and Translations in the console (decision 0063).

- /team/currency: each entity's functional and reporting currency, the rate register (add
  a rate with its source), revaluation of foreign-currency accounts at the closing rate
  (preview, then post), and the trial balance translated to the reporting currency.
- /team/translations: how much of each door is translated and approved in each offered
  language, every draft waiting for a fluent reviewer, approval (never by the drafter;
  never with a prohibited glossary word), .po import from a translator and .po export.
- /team/residents/{id}/language: the primary and secondary language of a person in the
  household, recorded at that person's own request (set_by 'team_at_request')."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from upp.fx import rates as fx_rates
from upp.fx import service as fx
from upp.ledger import unit_of_work
from upp.ledger.books import use_books
from upp.locale import catalog
from upp.locale import preference as language_choice
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _agreement_or_404, _base, _today, properties, team_door

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "rate_saved": ("ok", "Rate recorded with its source."),
        "rate_refused": (
            "guidance",
            "A rate needs two different currencies, a date, a rate above zero and its source.",
        ),
        "revalued": (
            "ok",
            "Revaluation posted. Each difference is in Foreign exchange gain or loss.",
        ),
        "translation_approved": ("ok", "Approved. Readers in that language see it now."),
        "translation_refused": (
            "guidance",
            "Not approved. A translation is approved by someone other than its drafter and "
            "may not use a word the glossary does not allow.",
        ),
        "translation_retired": (
            "ok",
            "Retired. Readers see the English until another is approved.",
        ),
        "po_imported": ("ok", "Imported. Every string arrived as a draft for review."),
        "languages_saved": ("ok", "Languages saved, as the resident asked."),
        "languages_refused": (
            "guidance",
            "Choose a primary language from the list. The second language may be left blank "
            "and cannot repeat the first.",
        ),
    }
)


def _need(d, feature: str, right: str) -> None:
    if not d.can(feature, right):
        raise HTTPException(403, "Your role does not include this.")


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return None


# A person's languages, on the resident card -------------------------------------------------


def household_languages(conn, party_ids: list[uuid.UUID]) -> dict:
    """For the People card: each person's (primary, secondary), recorded as they asked."""
    return {pid: language_choice.languages(conn, pid) for pid in party_ids}


def known_languages(conn) -> list[dict]:
    return language_choice.known(conn)


@router.post("/residents/{agreement_id}/language")
async def resident_languages(request: Request, agreement_id: uuid.UUID):
    """A team member records the primary and secondary language a resident asked for. The
    record says it was set at the resident's request and by whom; it changes only the
    language of that person's door and messages, never a leasing or screening decision."""
    from upp.web.team_detail import household

    back = f"/team/residents/{agreement_id}#people"
    with team_door(request) as d:
        form = await form_of(request, d)
        _agreement_or_404(d, agreement_id)
        try:
            pid = uuid.UUID(form.get("person") or "")
        except ValueError as e:
            raise HTTPException(400, "Choose who.") from e
        if pid not in {p["id"] for p in household(d, agreement_id)}:
            raise HTTPException(400, "That person is not in this household.")
        conn = d.session.connection()
        tags = {lang["tag"] for lang in language_choice.known(conn)}
        primary = form.get("primary", "")
        secondary = form.get("secondary", "") or None
        if primary not in tags or (secondary is not None and secondary not in tags):
            return go(back, "languages_refused")
        if secondary == primary:
            return go(back, "languages_refused")
        conn.execute(text("SELECT set_config('upp.actor', :n, true)"), {"n": d.name})
        language_choice.choose(conn, pid, primary, "team_at_request", secondary)
    return go(back, "languages_saved")


# Currency -------------------------------------------------------------------------------------


@router.get("/currency")
def currency_home(request: Request, entity: str | None = None, as_of: str | None = None):
    with team_door(request) as d:
        ctx = _base(d, "currency")
        props = properties(d)
        conn = d.session.connection()
        chosen = {str(p["id"]): p for p in props}.get(entity or "", props[0] if props else None)
        currencies = [
            dict(r)
            for r in conn.execute(
                text("SELECT code, name, minor_units FROM fx.currency ORDER BY code")
            ).mappings()
        ]
        on = _date(as_of) or (_today(chosen["time_zone"]) if chosen else date.today())
        preview, problem, translated, functional, reporting = [], None, None, "USD", "USD"
        if chosen:
            functional, reporting = fx.currencies_of(conn, chosen["id"])
            try:
                preview = fx.revaluation_preview(conn, chosen["id"], on)
            except (fx_rates.RateMissing, fx.ForeignPostingRefused) as e:
                problem = str(e)
            try:
                translated = fx.translate(conn, chosen["id"], date(on.year, 1, 1), on)
            except (fx_rates.RateMissing, fx.EquityHistoryMissing) as e:
                problem = problem or str(e)
        return page(
            request,
            "team/currency.html",
            d,
            **ctx,
            chosen=chosen,
            currencies=currencies,
            rates=fx_rates.recent(conn),
            kinds=fx_rates.KINDS,
            on=on,
            preview=preview,
            problem=problem,
            translated=translated,
            functional=functional,
            reporting=reporting,
        )


@router.post("/currency/rates")
async def add_rate(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        _need(d, "acct.currency", "A")
        base, quote = form.get("base", ""), form.get("quote", "")
        kind, source = form.get("kind", ""), (form.get("source") or "").strip()
        on = _date(form.get("as_of"))
        try:
            value = Decimal(form.get("rate", ""))
        except InvalidOperation:
            value = Decimal(0)
        if not (
            base
            and quote
            and base != quote
            and on
            and value > 0
            and source
            and kind in fx_rates.KINDS
        ):
            return go("/team/currency", "rate_refused")
        try:
            with d.session.begin_nested():
                fx_rates.record(
                    d.session.connection(),
                    base,
                    quote,
                    kind,
                    on,
                    value,
                    source,
                    (form.get("source_ref") or "").strip() or None,
                )
        except DBAPIError:
            return go("/team/currency", "rate_refused")
    return go("/team/currency", "rate_saved")


@router.post("/currency/revalue")
async def revalue(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        _need(d, "acct.currency", "E")
        try:
            entity = uuid.UUID(form.get("entity_id", ""))
        except ValueError:
            entity = None
        if entity not in {p["id"] for p in properties(d)}:
            raise HTTPException(404, "No such entity at your properties.")
        on = _date(form.get("as_of"))
        if on is None:
            return go(f"/team/currency?entity={entity}")
        actor = f"party:{d.party_id}"
    with unit_of_work(request.app.state.ledger) as s:
        s.connection().execute(text("SELECT set_config('upp.actor', :a, true)"), {"a": actor})
        books = use_books(s, entity)
        fx.revalue(s, books, on)
    return go(f"/team/currency?entity={entity}&as_of={on}", "revalued")


# Translations ---------------------------------------------------------------------------------


@router.get("/translations")
def translations_home(request: Request, language: str | None = None):
    with team_door(request) as d:
        ctx = _base(d, "translations")
        conn = d.session.connection()
        offered = [x for x in language_choice.offered(conn) if x["tag"] != catalog.SOURCE_LANGUAGE]
        known = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT tag, english_name, native_name, direction, offered "
                    "FROM locale.language WHERE tag <> 'en' ORDER BY english_name"
                )
            ).mappings()
        ]
        lang = (
            language
            if language in {k["tag"] for k in known}
            else (offered[0]["tag"] if offered else None)
        )
        doors = []
        resident = catalog.door_strings("resident")
        for k in known:
            cov = catalog.coverage(conn, k["tag"], resident)
            doors.append({**k, "resident": cov})
        drafts = []
        if lang:
            drafts = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT m.id, m.msgid, m.msgstr, m.source, m.canon_text, m.drafted_by, "
                        "m.recorded_at, "
                        "(SELECT a.msgstr FROM locale.message a WHERE a.language = m.language "
                        "  AND a.context = m.context AND a.msgid = m.msgid "
                        "  AND a.status = 'approved') AS current "
                        "FROM locale.message m WHERE m.language = :l AND m.status = 'draft' "
                        "ORDER BY m.msgid LIMIT 400"
                    ),
                    {"l": lang},
                ).mappings()
            ]
        glossary = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT term, instead, source FROM locale.glossary WHERE language = :l "
                    "ORDER BY term"
                ),
                {"l": lang},
            ).mappings()
        ]
        missing = catalog.coverage(conn, lang, resident)["missing"] if lang else []
        return page(
            request,
            "team/translations.html",
            d,
            **ctx,
            doors=doors,
            lang=lang,
            known=known,
            drafts=drafts,
            glossary=glossary,
            missing=missing,
            misses=sum(n for (lg, _m), n in catalog.misses.items() if lg == lang),
            me_actor=str(d.party_id),
        )


@router.post("/translations/{message_id}/approve")
async def approve(request: Request, message_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _need(d, "comms.translations", "E")
        lang = d.value("SELECT language FROM locale.message WHERE id = :i", i=message_id)
        if lang is None:
            raise HTTPException(404, "No such translation.")
        try:
            with d.session.begin_nested():
                catalog.approve(d.session.connection(), message_id)
        except DBAPIError:
            return go(f"/team/translations?language={lang}", "translation_refused")
    catalog.refresh(force=True)
    return go(f"/team/translations?language={lang}", "translation_approved")


@router.post("/translations/{message_id}/retire")
async def retire(request: Request, message_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _need(d, "comms.translations", "D")
        lang = d.value("SELECT language FROM locale.message WHERE id = :i", i=message_id)
        if lang is None:
            raise HTTPException(404, "No such translation.")
        catalog.retire(d.session.connection(), message_id)
    catalog.refresh(force=True)
    return go(f"/team/translations?language={lang}", "translation_retired")


@router.post("/translations/import")
async def import_po(request: Request):
    """A translator's .po file. Every string arrives as a draft for a fluent reviewer."""
    import tempfile

    with team_door(request) as d:
        await form_of(request, d)
        _need(d, "comms.translations", "A")
        form = await request.form()
        lang = str(form.get("language", ""))
        upload = form.get("po")
        known = {r[0] for r in d.session.execute(text("SELECT tag FROM locale.language"))}
        if lang not in known or lang == "en" or upload is None or isinstance(upload, str):
            return go("/team/translations")
        raw = await upload.read()
        if len(raw) > 2_000_000:
            return go(f"/team/translations?language={lang}")
        with tempfile.NamedTemporaryFile(suffix=".po") as fh:
            fh.write(raw)
            fh.flush()
            with d.session.begin_nested():
                catalog.load_po(d.session.connection(), fh.name, lang, source="translator")
    return go(f"/team/translations?language={lang}", "po_imported")


@router.get("/translations/{language}.po")
def export_po(request: Request, language: str):
    with team_door(request) as d:
        _need(d, "comms.translations", "V")
        known = {r[0] for r in d.session.execute(text("SELECT tag FROM locale.language"))}
        if language not in known or language == "en":
            raise HTTPException(404, "No such language.")
        body = catalog.export_po(d.session.connection(), language, catalog.door_strings("resident"))
    name = f"ResidentDoor{language.replace('-', '')}_{date.today()}_v01.po"
    return Response(
        body,
        media_type="text/x-gettext-translation",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
