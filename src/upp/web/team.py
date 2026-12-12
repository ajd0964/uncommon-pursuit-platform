"""The team member console (F03.10): one workspace that puts the next action first, then the
person, then the standard for the moment.

Today is the front page: what needs a person now, in the order it is owed. Every row leads
to the one screen where it is finished, and every finished act returns to where the team
member was, so no task ends at a dead end."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from upp.access.catalog import guard_for
from upp.access.store import rights_of
from upp.agreement.legal import (
    OUTCOME_WORDS,
    OUTCOMES,
    REASON_WORDS,
    REASONS,
    STAGE_WORDS,
    STAGES,
)
from upp.agreement.legal import history as legal_history
from upp.agreement.promise import CHANNEL_WORDS as PROMISE_CHANNEL_WORDS
from upp.agreement.promise import CHANNELS as PROMISE_CHANNELS
from upp.agreement.promise import LONGEST as PROMISE_LONGEST
from upp.agreement.promise import STATUS_WORDS as PROMISE_WORDS
from upp.agreement.promise import current as current_promise
from upp.agreement.promise import promises as promises_for
from upp.agreement.signing import SigningRefused, record_welcome_moment, send_lease
from upp.comms.providers import Sender, configured
from upp.comms.service import CHANNELS as COMM_CHANNELS
from upp.comms.service import OPTIONAL as COMM_OPTIONAL
from upp.comms.service import PURPOSES as COMM_PURPOSES
from upp.comms.service import STATUS_WORDS as COMM_STATUS
from upp.comms.service import messages_for
from upp.comms.service import preferences as comm_preferences
from upp.comms.service import status_label as comm_status_label
from upp.notify import events
from upp.receivables.methods import ALSO_ACCEPTED as PAY_ALSO
from upp.receivables.methods import METHODS as PAY_METHODS
from upp.receivables.methods import PREFERRED as PAY_PREFERRED
from upp.receivables.service import record_payment, run_rent
from upp.service import field as fs
from upp.service.access import photos as issue_photos
from upp.service.service import next_standard_of_the_day, report_issue, respond
from upp.service.voice import VoiceRefused, add_voice, seconds_of, type_transcript
from upp.service.voice import notes as voice_notes
from upp.survey.poll import mine as polls_for
from upp.survey.service import follow_ups as survey_follow_ups
from upp.web.core import SCOPE_COOKIE, Door, door, form_of, go, page
from upp.web.details import labels_for

router = APIRouter(prefix="/team")

# D03 v94, Moment Two: a phone call and an email on the business day the lease is executed.
WELCOME_WINDOW = timedelta(days=7)

# What a team member records on a resident's behalf (D16 §03 Rule 2: accept every channel).
TEAM_CHANNELS = [
    ("phone", "Phone call"),
    ("in_person", "In person"),
    ("text", "Text message"),
    ("email", "Email"),
    ("staff_observed", "Noticed by the team"),
]
CATEGORIES = [
    ("routine_maintenance", "Something needs fixing"),
    ("emergency_maintenance", "Emergency: water, gas, electrical or safety"),
    ("resident_inquiry", "A question for the office"),
    ("noise_neighbor", "A neighbor concern"),
    ("other", "Something else"),
]


class team_door:
    def __init__(self, request: Request):
        self.request = request

    def __enter__(self) -> Door:
        self.cm = door(self.request)
        d = self.cm.__enter__()
        if not d.is_team:
            self.cm.__exit__(None, None, None)
            raise HTTPException(303, headers={"Location": "/"})
        d.held = rights_of(d.session, is_team=True)
        need = guard_for(self.request.url.path, self.request.method)
        if need and not d.can(*need):
            self.cm.__exit__(None, None, None)
            raise HTTPException(403, "Your role does not include this. Ask your administrator.")
        apply_scope(d, self.request.cookies.get(SCOPE_COOKIE))
        return d

    def __exit__(self, *exc):
        return self.cm.__exit__(*exc)


def apply_scope(d: Door, chosen: str | None) -> None:
    """Narrow the request to the asset the caller chose in the scope selector (decision
    0016). Row-level security still decides what is visible; the scope only chooses which
    of the visible assets the asset screens open to. The portfolio screens read
    all_properties; every other screen works on one asset, the chosen one or, before any
    choice, the first by name."""
    d.all_properties = list(d.team_properties)
    if not d.all_properties:
        return
    target = None
    if chosen and chosen != "portfolio":
        try:
            target = uuid.UUID(chosen)
        except ValueError:
            target = None
    if target not in d.all_properties:
        target = d.value(
            "SELECT e.id FROM entity.entity e WHERE e.id = ANY(:p) "
            "ORDER BY coalesce(e.display_name, e.legal_name), e.id LIMIT 1",
            p=d.all_properties,
        )
    d.scope = target
    d.team_properties = [target]


def properties(d: Door) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT e.id, coalesce(e.display_name, e.legal_name) AS name, pp.time_zone, "
            "pp.primary_asset_class::text AS asset_class, e.shortcode, "
            "(SELECT count(*) FROM inventory.space s WHERE s.property_id = e.id "
            " AND s.space_type = 'lot' AND s.retired_at IS NULL) AS lots "
            "FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id "
            "WHERE e.id = ANY(:p) ORDER BY 2",
            p=d.team_properties,
        )
    ]


def _today(tz: str) -> date:
    return datetime.now(ZoneInfo(tz)).date()


def portfolio_properties(d: Door) -> list[dict]:
    """Every asset the caller can see, for the scope selector and the portfolio."""
    return [
        dict(r)
        for r in d.rows(
            "SELECT e.id, e.shortcode, coalesce(e.display_name, e.legal_name) AS name, "
            "pp.primary_asset_class AS asset_class, pp.time_zone, pp.locality, pp.region "
            "FROM entity.entity e JOIN inventory.property_profile pp ON pp.entity_id = e.id "
            "WHERE e.id = ANY(:p) ORDER BY 3",
            p=d.all_properties,
        )
    ]


def _base(d: Door, nav: str) -> dict:
    props = properties(d)
    return {
        "props": props,
        "prop": props[0] if props else None,
        "nav": nav,
        "nc": nav_counts(d),
        "assets": portfolio_properties(d),
        "scope": d.scope,
    }


# Counts beside the rail's entries (decision 0015): the same figures the screens open to.
NAV_COUNTS_SQL = """
SELECT
  (SELECT count(*) FROM agreement.agreement a WHERE a.property_id = ANY(:p)
      AND a.type IN ('lot_lease', 'residential_lease', 'commercial_lease', 'seasonal_stay')
      AND a.status NOT IN ('ended', 'cancelled')
      AND EXISTS (SELECT 1 FROM agreement.agreement_space x WHERE x.agreement_id = a.id))
      AS residents,
  (SELECT count(*) FROM inventory.space s WHERE s.property_id = ANY(:p)
      AND inventory.is_rentable(s.space_type) AND s.space_type NOT IN ('amenity', 'event_space')
      AND s.retired_at IS NULL) AS sites,
  (SELECT count(*) FROM service.service_issue i WHERE i.property_id = ANY(:p)
      AND i.status IN ('open', 'responded')) AS requests,
  (SELECT count(*) FROM (SELECT agreement_id FROM ledger.journal_line
      WHERE account_type = 'RECEIVABLE' AND property_id = ANY(:p) AND agreement_id IS NOT NULL
      GROUP BY agreement_id HAVING sum(signed_amount) > 0) x) AS owing,
  (SELECT count(DISTINCT o.parent_id) FROM entity.ownership o WHERE o.child_id = ANY(:all)
      AND o.valid @> current_date) AS owners,
  (SELECT count(*) FROM inventory.home_placement hp JOIN inventory.space s ON s.id = hp.lot_id
      WHERE hp.valid @> current_date AND s.property_id = ANY(:p)) AS homes,
  (SELECT count(*) FROM inventory.equipment q WHERE q.retired_at IS NULL
      AND q.property_id = ANY(:p)) AS equipment,
  (SELECT count(*) FROM service.vendor v WHERE v.retired_at IS NULL
      AND (v.home_property_id = ANY(:p) OR EXISTS (SELECT 1 FROM service.vendor_property vp
           WHERE vp.vendor_id = v.id AND vp.property_id = ANY(:p)))) AS vendors,
  (SELECT count(*) FROM amenity.amenity am WHERE am.property_id = ANY(:p)
      AND am.retired_at IS NULL) AS amenities,
  (SELECT count(*) FROM survey.follow_up f WHERE f.property_id = ANY(:p)
      AND f.closed_at IS NULL AND f.kind = 'recovery') AS follow_ups,
  (SELECT count(*) FROM survey.survey v WHERE v.property_id = ANY(:p) AND v.kind = 'poll'
      AND v.status = 'live' AND v.closes_on >= current_date) AS polls,
  (SELECT count(*) FROM service.pm_occurrence o JOIN service.pm_plan pl ON pl.id = o.plan_id
      WHERE pl.property_id = ANY(:p) AND o.completed_at IS NULL AND o.skipped_at IS NULL
      AND o.due_on < current_date) AS pm_overdue,
  (SELECT count(*) FROM frontdesk.package k WHERE k.outcome IS NULL
      AND k.property_id = ANY(:p)) AS packages,
  (SELECT count(*) FROM payables.bill b WHERE b.property_id = ANY(:p)
      AND b.status = 'received') AS ap_waiting,
  (SELECT count(*) FROM close.task t JOIN close.run r ON r.id = t.run_id
    WHERE r.entity_id = ANY(:p) AND r.state = 'in_progress'
      AND t.state = 'prepared') AS close_waiting,
  (SELECT count(*) FROM service.intake n WHERE n.property_id = ANY(:p)
      AND NOT EXISTS (SELECT 1 FROM service.intake_outcome o WHERE o.intake_id = n.id))
      AS intake,
  (SELECT count(*) FROM ai.action x WHERE x.property_id = ANY(:p) AND x.status = 'drafted'
      AND coalesce(x.subject_kind, '') <> 'intake'
      AND NOT EXISTS (SELECT 1 FROM ai.review r WHERE r.action_id = x.id)) AS ai_drafts,
  (SELECT count(*) FROM fairhousing.request r WHERE r.property_id = ANY(:p)
      AND r.status = 'open') AS accommodations
"""


def nav_counts(d: Door) -> dict:
    row = d.row(NAV_COUNTS_SQL, p=d.team_properties, all=d.all_properties)
    return dict(row) if row else {}


RESIDENTS_SQL = """
SELECT a.id, a.reference, a.status, a.property_id, a.activated_at,
       coalesce((SELECT string_agg(coalesce(p.organization_name, concat_ws(' ', p.given_name,
           p.family_name)), ' & '
                                   ORDER BY ap.id)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = a.id AND ap.role = 'lessee'), '') AS names,
       (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
           ON sp.id = s.space_id WHERE s.agreement_id = a.id ORDER BY sp.code LIMIT 1) AS site,
       (SELECT sp.id FROM agreement.agreement_space s JOIN inventory.space sp
           ON sp.id = s.space_id WHERE s.agreement_id = a.id ORDER BY sp.code LIMIT 1) AS site_id,
       coalesce(b.balance, 0) AS balance,
       (SELECT count(*) FROM service.service_issue i WHERE i.agreement_id = a.id
           AND i.status IN ('open', 'responded')) AS open_requests,
       (SELECT ls.stage::text FROM agreement.legal_status ls WHERE ls.agreement_id = a.id
           AND ls.closed_at IS NULL) AS legal_stage
  FROM agreement.agreement a
  LEFT JOIN (SELECT agreement_id, sum(signed_amount) AS balance FROM ledger.journal_line
              WHERE account_type = 'RECEIVABLE' AND property_id = ANY(:props)
              GROUP BY agreement_id) b ON b.agreement_id = a.id
 WHERE a.property_id = ANY(:props) AND a.status <> 'cancelled'
   AND a.type IN ('lot_lease', 'residential_lease', 'commercial_lease', 'seasonal_stay')
"""


def residents(d: Door, *, q: str = "", show: str = "all") -> list[dict]:
    rows = [dict(r) for r in d.rows(RESIDENTS_SQL, props=d.team_properties)]
    if q:
        needle = q.casefold()
        rows = [
            r
            for r in rows
            if needle in r["names"].casefold()
            or needle in (r["site"] or "").casefold()
            or needle in r["reference"].casefold()
        ]
    if show == "owing":
        rows = [r for r in rows if r["balance"] > 0]
        rows.sort(key=lambda r: -r["balance"])
        return rows
    if show == "waiting":
        rows = [r for r in rows if r["status"] in ("draft", "pending_signature")]
    elif show == "past":
        rows = [r for r in rows if r["status"] == "ended" or r["site"] is None]
    else:
        rows = [r for r in rows if r["site"] is not None and r["status"] != "ended"]
    rows.sort(key=lambda r: (r["site"] is None, r["site"] or "", r["reference"]))
    return rows


STATUS_WORDS = {
    "draft": "Lease not yet sent",
    "pending_signature": "Waiting for signature",
    "active": "Active",
    "notice_given": "Notice given",
    "ended": "Moved out",
    "cancelled": "Cancelled",
}


# Today -----------------------------------------------------------------------------------


@router.get("")
def today(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "today")
        prop = ctx["prop"]
        tz = prop["time_zone"] if prop else "UTC"
        everyone = residents(d, show="all")
        standard = None
        if prop:
            number = next_standard_of_the_day(d.session, prop["id"])
            standard = {
                "number": number,
                "name": d.value(
                    "SELECT name FROM service.seven_standards WHERE number = :n", n=number
                ),
            }
        soon = datetime.now(ZoneInfo(tz)) + timedelta(hours=2)
        requests = d.rows(
            "SELECT i.id, i.summary, i.category, i.status, i.response_due, i.resolution_due, "
            "c.response_late, c.resolution_late, i.agreement_id, "
            "(SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) "
            "FROM identity.party p "
            " WHERE p.id = i.party_id) AS who, "
            "(SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp "
            " ON sp.id = s.space_id WHERE s.agreement_id = i.agreement_id LIMIT 1) AS site "
            "FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id "
            "WHERE i.property_id = ANY(:p) AND i.status IN ('open', 'responded') "
            "AND (c.response_late OR c.resolution_late OR "
            "     (i.status = 'open' AND i.response_due <= :soon) OR i.category = "
            "     'emergency_maintenance') "
            "ORDER BY coalesce(CASE WHEN i.status = 'open' THEN i.response_due END, "
            "i.resolution_due) NULLS LAST LIMIT 12",
            p=d.team_properties,
            soon=soon,
        )
        welcome = d.rows(
            "SELECT a.id, a.activated_at, "
            "(SELECT string_agg(coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)), ' & ') FROM "
            " agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
            " WHERE ap.agreement_id = a.id AND ap.role = 'lessee') AS names, "
            "(SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp "
            " ON sp.id = s.space_id WHERE s.agreement_id = a.id LIMIT 1) AS site, "
            "EXISTS (SELECT 1 FROM agreement.welcome_moment w WHERE w.agreement_id = a.id "
            " AND w.moment = 'lease_execution_call') AS called, "
            "EXISTS (SELECT 1 FROM agreement.welcome_moment w WHERE w.agreement_id = a.id "
            " AND w.moment = 'lease_execution_email') AS emailed "
            "FROM agreement.agreement a WHERE a.property_id = ANY(:p) AND a.status = 'active' "
            "AND a.activated_at >= now() - :w ORDER BY a.activated_at",
            p=d.team_properties,
            w=WELCOME_WINDOW,
        )
        welcome = [w for w in welcome if not (w["called"] and w["emailed"])]
        drafts = [r for r in everyone if r["status"] == "draft"]
        pending = [r for r in everyone if r["status"] == "pending_signature"]
        # Everyone who owes, former residents included, so the figure is the one the open
        # balance screen opens to (decision 0012).
        owing = residents(d, show="owing")
        open_requests = d.value(
            "SELECT count(*) FROM service.service_issue WHERE property_id = ANY(:p) "
            "AND status IN ('open', 'responded')",
            p=d.team_properties,
        )
        lots = sum(p["lots"] for p in ctx["props"])
        return page(
            request,
            "team/today.html",
            d,
            **ctx,
            tz=tz,
            today=_today(tz),
            standard=standard,
            requests=requests,
            welcome=welcome,
            drafts=drafts,
            pending=pending,
            owing=owing,
            owed=sum((r["balance"] for r in owing), Decimal(0)),
            open_requests=open_requests,
            occupied=len(everyone),
            lots=lots,
            active=sum(1 for r in everyone if r["status"] == "active"),
            survey_follow=[
                f
                for f in survey_follow_ups(d.session, d.team_properties, limit=8)
                if f["kind"] == "recovery"
            ],
            polls_for_me=polls_for(d.session, d.party_id, _today(tz)),
        )


# Residents --------------------------------------------------------------------------------


@router.get("/residents")
def resident_list(request: Request, q: str = "", show: str = "all"):
    with team_door(request) as d:
        from upp.web import views

        rows, vb = views.bar(request, d, views.RESIDENTS, residents(d, q=q.strip(), show=show))
        return page(
            request,
            "team/residents.html",
            d,
            **_base(d, "residents"),
            rows=rows,
            vb=vb,
            q=q,
            show=show,
            status_words=STATUS_WORDS,
            stage_words=STAGE_WORDS,
        )


def reach(people: list[dict]) -> dict:
    """How to reach the household from the header (decision 0025): the first person on the
    lease with each channel. Call takes a voice number, else a mobile one; Text takes only a
    number held as mobile (sms); Email takes an email address."""
    lessees = [p for p in people if p["role"] == "lessee"] or people
    found: dict = {"call": None, "text": None, "email": None}
    for p in lessees:
        by = {}
        for c in p["contacts"]:
            by.setdefault(c["channel"], c["value"])
        if not found["call"] and (by.get("voice") or by.get("sms")):
            found["call"] = (p["name"], by.get("voice") or by.get("sms"))
        if not found["text"] and by.get("sms"):
            found["text"] = (p["name"], by["sms"])
        if not found["email"] and by.get("email"):
            found["email"] = (p["name"], by["email"])
    return found


def _copilot(d: Door, property_id: uuid.UUID, agreement_id: uuid.UUID) -> dict:
    """The brief card on the household (decision 0058): None hides it from a role without the
    copilot; False shows it switched off here."""
    if not d.can("ai.copilot", "V"):
        return {"copilot_on": None, "brief": None}
    from upp.ai import service as ai

    return {
        "copilot_on": ai.is_on(d.session, "A07", property_id) and d.can("ai.copilot", "A"),
        "brief": ai.latest_answer(d.session, "A07", ("household", agreement_id)),
    }


def _languages_card(d: Door, people: list[dict]) -> dict:
    """Primary and secondary language selectors on the People card (decision 0068)."""
    from upp.web.team_locale import household_languages, known_languages

    conn = d.session.connection()
    return {
        "langs": household_languages(conn, [p["id"] for p in people]),
        "known_langs": known_languages(conn),
    }


def _agreement_or_404(d: Door, agreement_id: uuid.UUID) -> dict:
    a = d.row(RESIDENTS_SQL + " AND a.id = :a", props=d.team_properties, a=agreement_id)
    if a is None:
        raise HTTPException(404, "No such resident at your community.")
    return dict(a)


@router.get("/residents/{agreement_id}")
def resident_detail(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        a = _agreement_or_404(d, agreement_id)
        version = d.row("SELECT * FROM agreement.current_version(:a)", a=agreement_id)
        signers = d.rows(
            "SELECT p.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name, s.signed_at, "
            "s.method FROM agreement.agreement_party ap JOIN identity.party p "
            "ON p.id = ap.party_id LEFT JOIN agreement.signature s ON s.party_id = p.id "
            "AND s.term_version_id = :v WHERE ap.agreement_id = :a AND ap.role = 'lessee' "
            "ORDER BY ap.id",
            a=agreement_id,
            v=version["id"] if version else None,
        )
        charges = d.rows(
            "SELECT code, description, amount, due_day FROM agreement.charge_schedule "
            "WHERE agreement_id = :a AND frequency = 'monthly' AND effective @> current_date "
            "ORDER BY amount DESC",
            a=agreement_id,
        )
        from upp.web.team_detail import (
            aging,
            documents_for,
            household,
            lease_summary,
            openable,
            site_of,
            statement_lines,
        )
        from upp.web.timeline import timeline

        lines = statement_lines(d, agreement_id)
        deposit = d.value(
            "SELECT -coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
            "JOIN ledger.account acc ON acc.id = j.account_id WHERE j.agreement_id = :a "
            "AND lower(acc.name) = 'security deposits held'",
            a=agreement_id,
        )
        # The deposit the lease calls for, less what has been received (decision 0084), and
        # where its collectibility stands.
        deposit_due = d.value(
            "SELECT greatest(coalesce((SELECT sum(amount) FROM agreement.charge_schedule "
            "WHERE agreement_id = :a AND code = 'security_deposit'), 0) - coalesce((SELECT "
            "sum(amount) FROM ledger.deposit WHERE agreement_id = :a), 0), 0)",
            a=agreement_id,
        )
        from upp.receivables.collectibility import LEASE_TYPES, latest, reserved_on
        from upp.web.team_collectibility import PROBLEMS as COLLECT_PROBLEMS

        conn = d.session.connection()
        collect = latest(conn, agreement_id)
        reserved = reserved_on(conn, agreement_id)
        # What a write-off would take: the open charges (an opening balance carried over from
        # another system is not a charge and stays until it is billed as one).
        open_charges = d.value(
            "SELECT coalesce(sum(open_amount), 0) FROM ledger.open_charge WHERE agreement_id = :a",
            a=agreement_id,
        )
        is_lease = d.value(
            "SELECT type::text FROM agreement.agreement WHERE id = :a", a=agreement_id
        )
        requests = d.rows(
            "SELECT i.id, i.summary, i.status, i.reported_at, i.response_due, i.category, "
            "i.responded_at, i.resolved_at, c.response_late FROM service.service_issue i "
            "JOIN service.issue_clock c ON c.id = i.id WHERE i.agreement_id = :a "
            "ORDER BY i.reported_at DESC LIMIT 8",
            a=agreement_id,
        )
        moments = {
            r["moment"]: r
            for r in d.rows(
                "SELECT moment, done_at FROM agreement.welcome_moment WHERE agreement_id = :a",
                a=agreement_id,
            )
        }
        bank = _operating_account(d, a["property_id"])
        prop = next(p for p in properties(d) if p["id"] == a["property_id"])
        people = household(d, agreement_id)
        matters = legal_history(d.session, agreement_id)
        today_local = _today(prop["time_zone"])
        promises = promises_for(d.session, [agreement_id], today_local)
        a["shortcode"] = d.value("SELECT shortcode FROM entity.entity WHERE id = :p", p=prop["id"])
        return page(
            request,
            "team/resident.html",
            d,
            **_base(d, "residents"),
            a=a,
            labels=labels_for(d, "agreement", [agreement_id]).get(agreement_id, []),
            tz=prop["time_zone"],
            version=version,
            signers=signers,
            sign_in_access=sign_in_access_for(d, [s["id"] for s in signers]),
            charges=charges,
            monthly=sum((c["amount"] for c in charges), Decimal(0)),
            recent=list(reversed(lines))[:14],
            more_lines=max(len(lines) - 14, 0),
            line_count=len(lines),
            aged=aging(d, [a]) if a["balance"] > 0 else None,
            last_payment=next((x for x in reversed(lines) if x["amount"] < 0), None),
            activity=timeline(d, prop, agreement_id, today_local)[:8],
            people=people,
            reach=reach(people),
            messages=messages_for(d.session, agreement_id, 5),
            my_phone=d.value(
                "SELECT value FROM identity.contact_point WHERE party_id = :p AND channel IN "
                "('voice', 'sms') AND retired_at IS NULL ORDER BY (channel = 'voice') DESC, "
                "created_at DESC LIMIT 1",
                p=d.party_id,
            ),
            prefs=comm_preferences(d.session, [p["id"] for p in people]),
            **_languages_card(d, people),
            comm_channels=COMM_CHANNELS,
            comm_channel_words=dict(COMM_CHANNELS),
            comm_purposes=COMM_PURPOSES,
            comm_status=COMM_STATUS,
            comm_label=comm_status_label,
            comm_optional=COMM_OPTIONAL,
            comm_live=type(getattr(request.app.state, "sender", None) or configured())
            is not Sender,
            promises=promises,
            promise=current_promise(promises).get(agreement_id),
            promise_channels=PROMISE_CHANNELS,
            promise_channel_words=PROMISE_CHANNEL_WORDS,
            promise_words=PROMISE_WORDS,
            promise_latest=today_local + timedelta(days=PROMISE_LONGEST),
            matters=matters,
            legal=next((m for m in matters if m["closed_at"] is None), None),
            legal_reasons=REASONS,
            legal_stages=STAGES,
            legal_outcomes=OUTCOMES,
            stage_words=STAGE_WORDS,
            reason_words=REASON_WORDS,
            outcome_words=OUTCOME_WORDS,
            home_site=site_of(d, agreement_id),
            today_local=today_local,
            lease=lease_summary(d, agreement_id),
            documents=openable(d, documents_for(d, agreement_id)),
            deposit=deposit,
            deposit_due=deposit_due,
            collect=collect,
            reserved=reserved,
            open_charges=open_charges,
            is_lease=is_lease in LEASE_TYPES,
            can_close=d.can("acct.close", "AE"),
            collect_problems=COLLECT_PROBLEMS,
            can_receive_deposit=d.value(
                "SELECT EXISTS (SELECT 1 FROM ledger.bank_account b JOIN agreement.agreement a "
                "ON a.issuing_entity_id = b.entity_id WHERE a.id = :a AND b.is_trust "
                "AND b.purpose = 'security_deposits' AND b.closed_on IS NULL)",
                a=agreement_id,
            ),
            requests=requests,
            **_copilot(d, a["property_id"], agreement_id),
            moments=moments,
            welcome_due=a["status"] == "active"
            and a["activated_at"] is not None
            and a["activated_at"] >= datetime.now(a["activated_at"].tzinfo) - WELCOME_WINDOW,
            can_take_payment=bank is not None,
            status_words=STATUS_WORDS,
            categories=CATEGORIES,
            channels=TEAM_CHANNELS,
            methods_preferred=PAY_PREFERRED,
            methods_also=PAY_ALSO,
            problem=request.query_params.get("problem"),
        )


@router.post("/residents/{agreement_id}/send-lease")
async def send_one(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _agreement_or_404(d, agreement_id)
        try:
            with d.session.begin_nested():
                send_lease(d.session, agreement_id, actor=f"party:{d.party_id}")
        except SigningRefused as why:
            # Say why it was not sent (decision 0082), never a silent return to the page.
            words = str(why)
            key = (
                "signed"
                if "already signed" in words
                else "no_signer"
                if "no resident" in words
                else "not_waiting"
            )
            return go(f"/team/residents/{agreement_id}?problem={key}")
        events.lease_sent(d.session, events.sender_of(request), agreement_id)
    return go(f"/team/residents/{agreement_id}", "sent")


@router.post("/leases/send-all")
async def send_all(request: Request):
    with team_door(request) as d:
        await form_of(request, d)
        for r in residents(d, show="waiting"):
            if r["status"] == "draft" and r["names"]:
                with d.session.begin_nested():
                    send_lease(d.session, r["id"], actor=f"party:{d.party_id}")
    return go("/team", "sent_all")


@router.post("/residents/{agreement_id}/welcome")
async def welcome_moment(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        moment = form.get("moment")
        if moment not in ("lease_execution_call", "lease_execution_email"):
            raise HTTPException(400)
        _agreement_or_404(d, agreement_id)
        record_welcome_moment(d.session, agreement_id, moment)
    back = form.get("back") or f"/team/residents/{agreement_id}"
    if not back.startswith("/team"):
        back = "/team"
    return go(back, "called" if moment.endswith("call") else "emailed")


def _operating_account(d: Door, property_id: uuid.UUID):
    return d.value(
        "SELECT b.id FROM ledger.bank_account b JOIN agreement.agreement a "
        "ON a.issuing_entity_id = b.entity_id WHERE a.property_id = :p "
        "AND b.purpose = 'operating' AND b.closed_on IS NULL ORDER BY b.opened_on LIMIT 1",
        p=property_id,
    )


def _amount(raw: str | None) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v > 0 else None


@router.post("/residents/{agreement_id}/payment")
async def take_payment(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        bank = _operating_account(d, a["property_id"])
        amount = _amount(form.get("amount"))
        method = form.get("method")
        reference = (form.get("reference") or "").strip() or None
        if bank is None or amount is None or method not in dict(PAY_METHODS):
            return go(f"/team/residents/{agreement_id}?problem=amount")
        tz = next(p for p in properties(d) if p["id"] == a["property_id"])["time_zone"]
    record_payment(
        request.app.state.ledger,
        agreement_id,
        amount=amount,
        method=method,
        received_on=_today(tz),
        bank_account_id=bank,
        reference=reference,
    )
    return go(f"/team/residents/{agreement_id}", "paid")


@router.post("/residents/{agreement_id}/request")
async def report_for_resident(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        words = (form.get("their_words") or "").strip()
        category = form.get("category")
        channel = form.get("channel")
        if not words or category not in dict(CATEGORIES) or channel not in dict(TEAM_CHANNELS):
            return go(f"/team/residents/{agreement_id}?problem=request")
        party = d.value(
            "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
            "AND role = 'lessee' ORDER BY id LIMIT 1",
            a=agreement_id,
        )
        report_issue(
            d.session,
            property_id=a["property_id"],
            category=category,
            channel=channel,
            summary=_summary(words),
            their_words=words,
            party_id=party,
            agreement_id=agreement_id,
            actor=f"party:{d.party_id}",
        )
    return go(f"/team/residents/{agreement_id}", "reported")


def _summary(words: str) -> str:
    first = words.splitlines()[0].strip()
    return first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "..."


# Requests ----------------------------------------------------------------------------------

REQUEST_SQL = """
SELECT i.*, c.response_late, c.resolution_late, cat.name AS category_name,
       (SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) FROM
           identity.party p
         WHERE p.id = i.party_id) AS who,
       (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
           ON sp.id = s.space_id WHERE s.agreement_id = i.agreement_id LIMIT 1) AS site
  FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id
  JOIN service.issue_category cat ON cat.code = i.category
 WHERE i.property_id = ANY(:p)
"""


SERVICE_SQL = """
SELECT i.id, i.summary, i.status::text AS status, i.category, cat.name AS category_name,
       i.reported_at, i.response_due, i.responded_at, i.resolution_due, i.resolved_at,
       c.response_late, c.resolution_late, i.property_id, e.shortcode,
       (SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) FROM
           identity.party p
         WHERE p.id = i.party_id) AS who,
       (SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name)) FROM
           identity.party p
         WHERE p.id = i.assigned_to) AS assigned,
       (SELECT sp.code FROM inventory.space sp WHERE sp.id = i.space_id) AS space,
       (SELECT sp.code FROM agreement.agreement_space s JOIN inventory.space sp
           ON sp.id = s.space_id WHERE s.agreement_id = i.agreement_id LIMIT 1) AS site,
       EXISTS (SELECT 1 FROM service.recovery_case rc WHERE rc.issue_id = i.id) AS recovery
  FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id
  JOIN service.issue_category cat ON cat.code = i.category
  JOIN entity.entity e ON e.id = i.property_id
 WHERE i.property_id = ANY(:p) AND i.status <> 'cancelled'
"""

SERVICE_SHOW = {
    "open": lambda r: r["status"] in ("open", "responded"),
    "late": lambda r: (
        r["status"] in ("open", "responded") and (r["response_late"] or r["resolution_late"])
    ),
    "closed": lambda r: r["status"] in ("resolved", "closed"),
    "all": lambda r: True,
}


def _duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} m"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes:02d} m" if minutes else f"{hours} h"
    return f"{hours // 24} d"


def clock_state(r: dict, now: datetime) -> tuple[str, str]:
    """The clock in words and its tone: overdue (plum), due (attention), met (quiet)."""
    if r["status"] == "open":
        if r["response_due"] is None:
            return ("No clock", "")
        if r["response_late"]:
            return (
                f"Response overdue {_duration((now - r['response_due']).total_seconds())}",
                "urgent",
            )
        return ("Respond by", "attn")
    if r["status"] == "responded":
        if r["resolution_late"]:
            return ("Resolution overdue", "urgent")
        return ("Resolve by" if r["resolution_due"] else "In progress", "attn")
    if r["resolved_at"] is not None:
        took = _duration((r["resolved_at"] - r["reported_at"]).total_seconds())
        if r["response_late"] or r["resolution_late"]:
            return (f"Resolved late · {took}", "urgent")
        return (f"Resolved in {took}", "ok")
    return ("Closed", "")


@router.get("/requests")
def request_list(request: Request, show: str = "open", category: str = ""):
    """Service (decision 0019): every request with its D02 §06 clock in words, past-clock
    first, with the figures a manager reads first and the breakdowns by category and asset."""
    from statistics import median

    with team_door(request) as d:
        ctx = _base(d, "requests")
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        now = datetime.now(UTC)
        rows = [dict(r) for r in d.rows(SERVICE_SQL, p=d.team_properties)]
        for r in rows:
            r["clock"], r["tone"] = clock_state(r, now)
            r["due"] = r["response_due"] if r["status"] == "open" else r["resolution_due"]
        show = show if show in SERVICE_SHOW else "open"
        shown = [r for r in rows if SERVICE_SHOW[show](r)]
        if category:
            shown = [r for r in shown if r["category"] == category]
        from upp.web import views

        shown, vb = views.bar(request, d, views.REQUESTS, shown)
        rank = {"urgent": 0, "attn": 1, "": 2, "ok": 3}
        far = datetime.max.replace(tzinfo=UTC)
        shown.sort(
            key=lambda r: (rank.get(r["tone"], 2), r["due"] or far, -r["reported_at"].timestamp())
        )
        open_ = [r for r in rows if r["status"] in ("open", "responded")]
        late = [r for r in open_ if r["response_late"] or r["resolution_late"]]
        window = now - timedelta(days=30)
        clocked = [
            r
            for r in rows
            if r["reported_at"] >= window
            and r["response_due"] is not None
            and (r["responded_at"] is not None or r["response_late"])
        ]
        met = [r for r in clocked if not r["response_late"]]
        times = [
            (r["responded_at"] - r["reported_at"]).total_seconds()
            for r in rows
            if r["responded_at"] is not None and r["reported_at"] >= window
        ]
        resolved30 = [r for r in rows if r["resolved_at"] and r["resolved_at"] >= window]
        cats: dict[str, dict] = {}
        for r in rows:
            c = cats.setdefault(
                r["category"],
                {
                    "code": r["category"],
                    "name": r["category_name"],
                    "open": 0,
                    "late": 0,
                    "clocked": 0,
                    "met": 0,
                },
            )
            if r in open_:
                c["open"] += 1
            if r in late:
                c["late"] += 1
            if r in clocked:
                c["clocked"] += 1
                c["met"] += r in met
        assets: dict = {}
        for r in rows:
            a = assets.setdefault(
                r["shortcode"],
                {"code": r["shortcode"], "open": 0, "late": 0, "clocked": 0, "met": 0},
            )
            a["open"] += r in open_
            a["late"] += r in late
            a["clocked"] += r in clocked
            a["met"] += r in met
        return page(
            request,
            "team/requests.html",
            d,
            **ctx,
            rows=shown,
            vb=vb,
            show=show,
            category=category,
            categories_seen=sorted(cats.values(), key=lambda c: (-c["open"], c["name"])),
            by_asset=sorted(assets.values(), key=lambda a: a["code"]),
            open=open_,
            late=late,
            clocked=len(clocked),
            met=len(met),
            median_response=_duration(median(times)) if len(times) >= 10 else None,
            responses=len(times),
            resolved30=len(resolved30),
            recovery=sum(1 for r in rows if r["recovery"]),
            done=[r for r in rows if r["status"] in ("resolved", "closed")],
            tz=tz,
            many_assets=len(d.team_properties) > 1,
        )


@router.get("/requests/{issue_id}")
def request_detail(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "requests")
        i = d.row(REQUEST_SQL + " AND i.id = :i", p=d.team_properties, i=issue_id)
        if i is None:
            raise HTTPException(404, "No such request at your community.")
        events = d.rows(
            "SELECT e.kind, e.note, e.at, coalesce(p.organization_name, concat_ws(' ', "
            "p.given_name, p.family_name)) AS who "
            "FROM service.issue_event e LEFT JOIN identity.party p ON p.id = e.by_party "
            "WHERE e.issue_id = :i ORDER BY e.at",
            i=issue_id,
        )
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        site_id = i["space_id"] or d.value(
            "SELECT space_id FROM agreement.agreement_space WHERE agreement_id = :a LIMIT 1",
            a=i["agreement_id"],
        )
        gear = d.rows(
            "SELECT q.id, q.kind::text AS kind, q.label, q.place, sp.code AS site, "
            "(q.space_id IS NOT DISTINCT FROM :s) AS here FROM inventory.equipment q "
            "LEFT JOIN inventory.space sp ON sp.id = q.space_id WHERE q.property_id = :p "
            "AND (q.retired_at IS NULL OR q.id = :e) "
            "ORDER BY (q.space_id IS NOT DISTINCT FROM :s) DESC, q.place NULLS LAST, "
            "sp.code, q.kind",
            s=site_id,
            p=i["property_id"],
            e=i["equipment_id"],
        )
        from upp.service import pm
        from upp.service.access import access_now
        from upp.service.field import visit as fs_visit
        from upp.web import team_parts
        from upp.web.team_assets import KIND_WORDS

        pmo = pm.occurrence_for_issue(d.session, issue_id)
        kind = next((g["kind"] for g in gear if g["id"] == i["equipment_id"]), None)
        return page(
            request,
            "team/request.html",
            d,
            **ctx,
            pmo=pmo,
            parts=team_parts.request_parts(d, issue_id),
            stock_choices=team_parts.choices(d, i["property_id"], kind)
            if i["status"] in ("open", "responded")
            else [],
            checks=pm.checklist(d.session, pmo["id"]) if pmo else [],
            found_on=d.row(
                "SELECT o.issue_id, t.name FROM service.pm_occurrence o JOIN service.pm_plan pl "
                "ON pl.id = o.plan_id JOIN service.pm_template t ON t.id = pl.template_id "
                "WHERE o.id = :o",
                o=i["found_on_pm"],
            )
            if i.get("found_on_pm")
            else None,
            problem=request.query_params.get("problem"),
            i=i,
            events=events,
            tz=tz,
            gear=gear,
            kind_words=KIND_WORDS,
            acc=access_now(d.session, issue_id),
            sent=fs_visit(d.session, issue_id).sent,
            voices=voice_notes(d.session, issue_id),
            shots=issue_photos(d.session, issue_id),
        )


@router.post("/requests/{issue_id}/attach")
async def request_attach(request: Request, issue_id: uuid.UUID):
    """A photo or voice note from the console (decision 0051)."""
    with team_door(request) as d:
        await form_of(request, d)
        if not d.row(REQUEST_SQL + " AND i.id = :i", p=d.team_properties, i=issue_id):
            raise HTTPException(404)
        raw = await request.form()
        done = None
        photo, voice = raw.get("photo"), raw.get("voice")
        try:
            if photo is not None and not isinstance(photo, str) and photo.filename:
                with d.session.begin_nested():
                    fs.add_photo(
                        d.session,
                        issue_id,
                        stage=raw.get("stage") if raw.get("stage") == "after" else "before",
                        content=await photo.read(),
                        media_type=(photo.content_type or "").lower(),
                        by_party=d.party_id,
                    )
                done = "photo_saved"
        except ValueError:
            return go(f"/team/requests/{issue_id}", "photo_refused")
        try:
            if voice is not None and not isinstance(voice, str) and voice.filename:
                with d.session.begin_nested():
                    add_voice(
                        d.session,
                        issue_id,
                        content=await voice.read(),
                        media_type=voice.content_type or "",
                        by_party=d.party_id,
                        seconds=seconds_of(raw.get("voice_seconds")),
                    )
                done = "voice_saved"
        except VoiceRefused:
            return go(f"/team/requests/{issue_id}", "voice_refused")
    return go(f"/team/requests/{issue_id}", done)


@router.post("/requests/{issue_id}/voice/{voice_id}/transcript")
async def request_transcript(request: Request, issue_id: uuid.UUID, voice_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        if not d.row(REQUEST_SQL + " AND i.id = :i", p=d.team_properties, i=issue_id):
            raise HTTPException(404)
        if not d.value(
            "SELECT 1 FROM service.issue_voice WHERE id = :v AND issue_id = :i",
            v=voice_id,
            i=issue_id,
        ):
            raise HTTPException(404)
        try:
            type_transcript(d.session, voice_id, form.get("words", ""), d.party_id)
        except VoiceRefused:
            return go(f"/team/requests/{issue_id}")
    return go(f"/team/requests/{issue_id}", "transcript_saved")


@router.post("/requests/{issue_id}/{act}")
async def request_act(request: Request, issue_id: uuid.UUID, act: str):
    if act not in ("respond", "resolve"):
        raise HTTPException(404)
    with team_door(request) as d:
        form = await form_of(request, d)
        note = (form.get("note") or "").strip()
        if not d.row(REQUEST_SQL + " AND i.id = :i", p=d.team_properties, i=issue_id):
            raise HTTPException(404)
        if not note:
            return go(f"/team/requests/{issue_id}")
        from upp.service import pm
        from upp.service.actions import resolve_request

        if act == "resolve":
            # Preventive work is resolved by finishing its checklist (decision 0043).
            try:
                resolve_request(d.session, issue_id, note=note, by_party=d.party_id)
            except pm.ChecklistOpen:
                return go(f"/team/requests/{issue_id}?problem=checklist")
            events.service_update(d.session, events.sender_of(request), issue_id, act, note)
            return go(f"/team/requests/{issue_id}", "resolved")
        respond(d.session, issue_id, note=note, by_party=d.party_id)
        events.service_update(d.session, events.sender_of(request), issue_id, act, note)
    return go(f"/team/requests/{issue_id}", "responded" if act == "respond" else "resolved")


# Billing ------------------------------------------------------------------------------------


def _months(tz: str) -> list[date]:
    first = _today(tz).replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return [first, nxt]


@router.get("/billing")
def billing(request: Request, month: str | None = None):
    with team_door(request) as d:
        ctx = _base(d, "billing")
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        months = _months(tz)
        chosen = next((m for m in months if m.isoformat() == month), months[0])
        everyone = residents(d, show="all")
        billed = d.row(
            "SELECT count(DISTINCT agreement_id) AS leases, coalesce(sum(amount), 0) AS total "
            "FROM ledger.charge WHERE property_id = ANY(:p) AND charge_schedule_id IS NOT NULL "
            "AND code NOT LIKE 'amenity\\_%' AND lower(period) >= :m AND lower(period) < :n",
            p=d.team_properties,
            m=chosen,
            n=(chosen + timedelta(days=32)).replace(day=1),
        )
        due = d.row(
            "SELECT count(DISTINCT a.id) AS leases, coalesce(sum(cs.amount), 0) AS total "
            "FROM agreement.agreement a JOIN agreement.charge_schedule cs "
            "ON cs.agreement_id = a.id AND cs.frequency = 'monthly' "
            "AND cs.code NOT LIKE 'amenity\\_%' AND cs.effective @> "
            "CAST(:m AS date) WHERE a.property_id = ANY(:p) "
            "AND a.status IN ('active', 'notice_given')",
            p=d.team_properties,
            m=chosen,
        )
        return page(
            request,
            "team/billing.html",
            d,
            **ctx,
            months=months,
            chosen=chosen,
            billed=billed,
            due=due,
            waiting=sum(1 for r in everyone if r["status"] in ("draft", "pending_signature")),
        )


@router.post("/billing/run")
async def billing_run(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        tz = properties(d)[0]["time_zone"] if d.team_properties else "UTC"
        months = _months(tz)
        chosen = next((m for m in months if m.isoformat() == form.get("month")), None)
        if chosen is None:
            raise HTTPException(400)
        scope = list(d.team_properties)
    for prop in scope:
        run_rent(request.app.state.ledger, prop, chosen)
    return go(f"/team/billing?month={chosen.isoformat()}", "billed")


# Portal sign-in help (decision 0063) ----------------------------------------------------------


def sign_in_access_for(d: Door, parties: list) -> list[dict]:
    """The portal accounts of the people on a lease: whether each can sign in or is locked."""
    if not parties:
        return []
    return [
        dict(r)
        for r in d.rows(
            "SELECT ua.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS name, ua.disabled_at, "
            "coalesce(ua.locked_until > now(), false) AS locked FROM identity.user_account ua "
            "JOIN identity.party p ON p.id = ua.party_id WHERE ua.party_id = ANY(:ps) "
            "ORDER BY p.family_name, p.given_name",
            ps=list(parties),
        )
    ]


@router.post("/residents/{agreement_id}/sign-in/{action}")
async def resident_sign_in_help(request: Request, agreement_id: uuid.UUID, action: str):
    from upp.identity.service import release_lockout, reset_second_factor

    if action not in ("release", "reset"):
        raise HTTPException(404)
    with team_door(request) as d:
        form = await form_of(request, d)
        _agreement_or_404(d, agreement_id)
        try:
            account = uuid.UUID(form.get("account", ""))
        except ValueError as exc:
            raise HTTPException(400) from exc
        allowed = d.value(
            "SELECT 1 FROM identity.user_account ua JOIN agreement.agreement_party ap "
            "ON ap.party_id = ua.party_id WHERE ua.id = :u AND ap.agreement_id = :a",
            u=account,
            a=agreement_id,
        )
        if not allowed:
            raise HTTPException(404)
        if action == "release":
            release_lockout(d.session, account)
        else:
            reset_second_factor(d.session, account)
    return go(
        f"/team/residents/{agreement_id}",
        "sign_in_released" if action == "release" else "second_step_reset",
    )
