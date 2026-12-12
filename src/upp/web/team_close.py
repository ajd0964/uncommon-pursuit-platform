"""Month-End Close in the console (decision 0057): every entity's closes, and each close's
tasks in procedure order, the agents' workpapers, a person's sign-off, the soft close, close
adjustments, variance explanations, certification and lock, and reopening with a reason.
Proposals (decision 0060): computed bank matches with AI explanations (A25) and AI-drafted
variance explanations (A27), each accepted, edited or discarded by a person."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.close import agents, assist
from upp.close import service as close
from upp.close.procedure import (
    BY_CODE,
    CERTIFY_MONTH_BY,
    CERTIFY_YEAR_BY,
    business_day,
    month_end,
    year_end,
    year_opens_on,
)
from upp.ledger.books import STANDARD_CHART
from upp.notify import events
from upp.notify.events import sender_of as _sender
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, _today, properties, team_door

router = APIRouter(prefix="/team/close")

FLASHES.update(
    {
        "close_opened": ("ok", "Close opened with every task of the procedure."),
        "close_prepared": ("ok", "The agents have prepared their tasks. Each waits for review."),
        "close_signed": ("ok", "Signed off."),
        "close_returned": ("ok", "Returned. The agent prepares it again once it is put right."),
        "close_na": ("ok", "Marked not applicable, with the reason."),
        "close_explained": ("ok", "Explanation recorded."),
        "close_soft": ("ok", "Month soft closed. Only close adjustments post to it now."),
        "close_adjusted": ("ok", "Close adjustment posted and listed for review."),
        "close_schedules": ("ok", "Depreciation and prepaid expense posted through month end."),
        "close_allowance": ("ok", "Allowance for credit losses set for the month."),
        "close_certified": ("ok", "Certified. The month is locked and the package is filed."),
        "close_year": ("ok", "Year certified. The fiscal year is closed in the ledger."),
        "close_reopened": ("ok", "Reopened. The agents prepare their tasks again."),
        "close_proposed": ("ok", "Proposals are ready. Nothing changes until a person accepts."),
        "close_none": ("ok", "Nothing new to propose."),
        "close_accepted": ("ok", "Accepted and recorded as yours."),
        "close_discarded": ("ok", "Discarded. The record keeps it."),
        "close_reconciled": ("ok", "Reconciliation completed."),
    }
)

AGENT_NAMES = {k: v[0] for k, v in agents.AGENTS.items()}


def _ledger(request: Request):
    return request.app.state.ledger


def _is_principal(d) -> bool:
    return bool(d.held) and any(r.get("key") == "principal" for r in d.held.roles)


def _month(raw: str | None) -> date | None:
    try:
        y, m = (int(x) for x in (raw or "").split("-")[:2])
        return date(y, m, 1)
    except ValueError:
        return None


def _need(d, feature: str, right: str) -> None:
    if not d.can(feature, right):
        raise HTTPException(403, "Your role does not include this.")


def _run_or_404(d, run_id) -> dict:
    if d.value("SELECT 1 FROM close.run WHERE id = :r", r=run_id) is None:
        raise HTTPException(404, "No such close at your properties.")
    return close.run(d.session.connection(), run_id)


@router.get("")
def close_home(request: Request, entity: str | None = None):
    with team_door(request) as d:
        props = properties(d)
        ctx = _base(d, "close")
        if not props:
            return page(request, "team/close.html", d, **ctx, runs=[], periods=[], today=None)
        ids = {str(p["id"]): p for p in props}
        chosen = ids.get(entity or "", props[0])
        today = _today(chosen["time_zone"])
        conn = d.session.connection()
        last = close.closing_month(today)
        fy = agents.fiscal_year_start(conn, chosen["id"], last)
        return page(
            request,
            "team/close.html",
            d,
            **ctx,
            today=today,
            chosen=chosen,
            runs=close.overview(conn, [p["id"] for p in props]),
            periods=close.periods(conn, chosen["id"], 13, today),
            words=close.PERIOD_WORDS,
            last=last,
            certify_by=business_day(month_end(last), CERTIFY_MONTH_BY),
            fy=fy,
            year_opens=year_opens_on(fy),
            year_certify_by=business_day(year_end(fy), CERTIFY_YEAR_BY),
        )


@router.post("")
async def open_close(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        kind = form.get("kind", "month")
        _need(d, "acct.year_end" if kind == "year" else "acct.close", "A")
        try:
            entity = uuid.UUID(form.get("entity_id", ""))
        except ValueError:
            entity = None
        if entity not in {p["id"] for p in properties(d)}:
            raise HTTPException(404, "No such entity at your properties.")
        month = _month(form.get("month"))
        if month is None:
            return go("/team/close?problem=month")
        actor = f"party:{d.party_id}"
    try:
        run_id = close.open_run(_ledger(request), entity, kind, month, actor=actor)
    except close.Refused:
        return go("/team/close?problem=fiscal")
    return go(f"/team/close/{run_id}", "close_opened")


@router.get("/{run_id}")
def close_run(request: Request, run_id: uuid.UUID):
    with team_door(request) as d:
        r = _run_or_404(d, run_id)
        conn = d.session.connection()
        ts = close.tasks(conn, run_id)
        notes, offers, recs = {}, {}, []
        end = month_end(r["month"]) if r["kind"] == "month" else year_end(r["month"])
        for t in ts:
            t["step"] = BY_CODE.get(t["code"])
            t["agent_name"] = AGENT_NAMES.get(t["agent"] or "", "")
            if t["agent"] in ("flux", "annual_flux") and t["workpaper_id"]:
                notes[t["id"]] = close.flux_notes(conn, t["id"])
            if t["agent"] in ("flux", "annual_flux", "bank"):
                offers[t["id"]] = assist.proposals(conn, t["id"])
            if t["agent"] == "bank":
                recs = assist.reconciliations(conn, r["entity_id"], end)
        ai_on = {
            f: bool(d.value("SELECT ai.is_on(:f, :p)", f=f, p=r["entity_id"]))
            for f in ("A25", "A27")
        }
        done = sum(1 for t in ts if t["state"] in ("signed_off", "not_applicable"))
        chart = sorted(STANDARD_CHART)
        from upp.receivables.collectibility import estimate

        credit = estimate(conn, r["entity_id"], end) if r["kind"] == "month" else None
        return page(
            request,
            "team/close_run.html",
            d,
            **_base(d, "close"),
            r=r,
            tasks=ts,
            notes=notes,
            offers=offers,
            recs=recs,
            ai_on=ai_on,
            end=end,
            done=done,
            waiting=sum(1 for t in ts if t["state"] == "prepared"),
            exceptions=sum(1 for t in ts if t["state"] == "prepared" and t["ties"] is False),
            certify_by=business_day(
                end, CERTIFY_MONTH_BY if r["kind"] == "month" else CERTIFY_YEAR_BY
            ),
            history=close.certifications(conn, run_id),
            words=close.STATE_WORDS,
            period_words=close.PERIOD_WORDS,
            chart=chart,
            credit=credit,
            principal=_is_principal(d),
            problem=request.query_params.get("problem"),
        )


async def _act(request: Request, run_id: uuid.UUID, feature: str, right: str, step):
    back = f"/team/close/{run_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        r = _run_or_404(d, run_id)
        if feature == "certify":
            feature = "acct.year_end" if r["kind"] == "year" else "acct.close_certify"
        elif r["kind"] == "year" and feature == "acct.close":
            # A year's close is the year-end feature; reopening it is the Principal's act.
            feature, right = "acct.year_end", ("E" if right == "D" else right)
        _need(d, feature, right)
        who = {"party": d.party_id, "principal": _is_principal(d), "run": r}
    try:
        done = step(form, who)
    except close.Refused as e:
        from urllib.parse import quote

        return go(back + "?problem=" + quote(str(e)[:240]))
    return go(back, done)


def _task_id(form) -> uuid.UUID:
    try:
        return uuid.UUID(form.get("task_id", ""))
    except ValueError as e:
        raise close.Refused("No such task.") from e


def _task_in(request: Request, run_id: uuid.UUID, form) -> uuid.UUID:
    """The posted task, refused unless it belongs to this close (the route checked only the
    close, and the ledger role can reach every property's tasks)."""
    task_id = _task_id(form)
    _agent_in_run(request, run_id, task_id)
    return task_id


@router.post("/{run_id}/prepare")
async def prepare(request: Request, run_id: uuid.UUID):
    def step(form, who):
        if form.get("task_id"):
            task_id = _task_in(request, run_id, form)
            close.prepare(_ledger(request), task_id, actor=f"party:{who['party']}")
            tasks = [task_id]
        else:
            close.prepare_all(_ledger(request), run_id, actor=f"party:{who['party']}")
            tasks = None
        events.after(request, lambda s: events.close_prepared(s, _sender(request), run_id, tasks))
        return "close_prepared"

    return await _act(request, run_id, "acct.close", "A", step)


@router.post("/{run_id}/sign-off")
async def sign_off(request: Request, run_id: uuid.UUID):
    def step(form, who):
        close.sign_off(
            _ledger(request),
            _task_in(request, run_id, form),
            by_party=who["party"],
            note=form.get("note"),
        )
        return "close_signed"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/return")
async def return_task(request: Request, run_id: uuid.UUID):
    def step(form, who):
        close.return_task(
            _ledger(request),
            _task_in(request, run_id, form),
            by_party=who["party"],
            note=form.get("note", ""),
        )
        return "close_returned"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/not-applicable")
async def not_applicable(request: Request, run_id: uuid.UUID):
    def step(form, who):
        close.not_applicable(
            _ledger(request),
            _task_in(request, run_id, form),
            by_party=who["party"],
            reason=form.get("note", ""),
        )
        return "close_na"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/explain")
async def explain(request: Request, run_id: uuid.UUID):
    def step(form, who):
        try:
            account = int(form.get("account_id", ""))
        except ValueError as e:
            raise close.Refused("No such line.") from e
        close.explain(
            _ledger(request),
            _task_in(request, run_id, form),
            account,
            by_party=who["party"],
            explanation=form.get("explanation", ""),
        )
        return "close_explained"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/soft-close")
async def soft_close(request: Request, run_id: uuid.UUID):
    def step(form, who):
        close.soft_close(
            _ledger(request),
            run_id,
            by_party=who["party"],
            reason=(form.get("reason") or "").strip() or "Month-end close",
        )
        return "close_soft"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/adjust")
async def adjust(request: Request, run_id: uuid.UUID):
    def step(form, who):
        try:
            amount = Decimal((form.get("amount") or "").replace(",", "").replace("$", ""))
        except InvalidOperation as e:
            raise close.Refused("An adjustment needs an amount.") from e
        if form.get("debit") not in STANDARD_CHART or form.get("credit") not in STANDARD_CHART:
            raise close.Refused("Choose accounts from the chart.")
        close.post_adjustment(
            _ledger(request),
            run_id,
            by_party=who["party"],
            debit=form["debit"],
            credit=form["credit"],
            amount=amount,
            narration=form.get("narration", ""),
            reverses=form.get("reverses") == "1",
        )
        return "close_adjusted"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/schedules")
async def schedules(request: Request, run_id: uuid.UUID):
    """A person posts the month's depreciation and prepaid expense (decision 0083)."""

    def step(form, who):
        from upp.capital.service import depreciate
        from upp.close.procedure import month_end
        from upp.payables.service import amortize

        r = who["run"]
        if r["kind"] != "month":
            raise close.Refused("Depreciation and prepaids post by month.")
        end = month_end(r["month"])
        depreciate(_ledger(request), r["entity_id"], end)
        amortize(_ledger(request), r["entity_id"], end)
        return "close_schedules"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/credit-losses")
async def credit_losses(request: Request, run_id: uuid.UUID):
    """A person sets the month's allowance for credit losses with its basis (decision 0084)."""

    def step(form, who):
        close.set_credit_allowance(
            _ledger(request),
            run_id,
            by_party=who["party"],
            allowance=(form.get("allowance") or "").replace(",", "").replace("$", "").strip(),
            basis=form.get("basis", ""),
        )
        return "close_allowance"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/certify")
async def certify(request: Request, run_id: uuid.UUID):
    def step(form, who):
        close.certify(
            _ledger(request),
            run_id,
            by_party=who["party"],
            note=form.get("note", ""),
            is_principal=who["principal"],
        )
        events.after(
            request,
            lambda s: events.close_certified(s, _sender(request), run_id, who["party"]),
        )
        return "close_year" if who["run"]["kind"] == "year" else "close_certified"

    return await _act(request, run_id, "certify", "E", step)


@router.post("/{run_id}/reopen")
async def reopen(request: Request, run_id: uuid.UUID):
    def step(form, who):
        r = who["run"]
        if r["kind"] == "year":
            close.reopen_year(
                _ledger(request),
                run_id,
                by_party=who["party"],
                reason=form.get("reason", ""),
                is_principal=who["principal"],
            )
        else:
            close.reopen_month(
                _ledger(request),
                r["entity_id"],
                r["month"],
                by_party=who["party"],
                reason=form.get("reason", ""),
            )
        return "close_reopened"

    return await _act(request, run_id, "acct.close", "D", step)


def _proposal_id(form) -> uuid.UUID:
    try:
        return uuid.UUID(form.get("proposal_id", ""))
    except ValueError as e:
        raise close.Refused("No such proposal.") from e


def _agent_in_run(request: Request, run_id, task_id=None, proposal_id=None) -> str | None:
    """The task (or the proposal's task) belongs to this close; returns its agent."""
    with _ledger(request).connect() as c:
        if proposal_id is not None:
            task_id = c.execute(
                text("SELECT task_id FROM close.proposal WHERE id = :p"), {"p": proposal_id}
            ).scalar()
        row = c.execute(
            text("SELECT agent FROM close.task WHERE id = :t AND run_id = :r"),
            {"t": task_id, "r": run_id},
        ).first()
    if row is None:
        raise close.Refused("That is not part of this close.")
    return row.agent


@router.post("/{run_id}/propose")
async def propose(request: Request, run_id: uuid.UUID):
    """Bank match proposals on the bank task, or AI explanations on a flux task."""

    def step(form, who):
        task_id = _task_id(form)
        if _agent_in_run(request, run_id, task_id) == "bank":
            made = assist.propose_matches(_ledger(request), task_id, by_party=who["party"])
        else:
            made = assist.draft_explanations(_ledger(request), task_id, by_party=who["party"])
        return "close_proposed" if made else "close_none"

    return await _act(request, run_id, "acct.close", "A", step)


@router.post("/{run_id}/proposal")
async def decide(request: Request, run_id: uuid.UUID):
    def step(form, who):
        pid = _proposal_id(form)
        _agent_in_run(request, run_id, proposal_id=pid)
        act = form.get("act")
        if act == "accept":
            assist.accept_match(_ledger(request), pid, by_party=who["party"])
        elif act == "use":
            assist.use_explanation(
                _ledger(request), pid, by_party=who["party"], final_text=form.get("text")
            )
        elif act == "discard":
            assist.discard(_ledger(request), pid, by_party=who["party"], note=form.get("note"))
            return "close_discarded"
        else:
            raise close.Refused("Accept, use or discard.")
        return "close_accepted"

    return await _act(request, run_id, "acct.close", "E", step)


@router.post("/{run_id}/reconciled")
async def reconciled(request: Request, run_id: uuid.UUID):
    def step(form, who):
        task_id = _task_id(form)
        _agent_in_run(request, run_id, task_id)
        try:
            statement = uuid.UUID(form.get("statement_id", ""))
        except ValueError as e:
            raise close.Refused("No such statement.") from e
        assist.complete_reconciliation(_ledger(request), task_id, statement, by_party=who["party"])
        return "close_reconciled"

    return await _act(request, run_id, "acct.close", "E", step)
