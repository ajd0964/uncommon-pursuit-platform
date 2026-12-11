"""The vendor register (decision 0028).

Every outside business that does work at the properties under the caller's access: its
trade, how to reach it, its license, when its certificate of insurance runs to, whether a
W-9 is on file, the properties it serves and the work orders it has been sent.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request

from upp.comms.calls import calls as vendor_calls
from upp.comms.calls import seconds_words
from upp.web.core import form_of, go, page
from upp.web.team import _base, _today, properties, team_door
from upp.web.vocab import REGION_CODES, REGIONS

router = APIRouter(prefix="/team")

TRADES = (
    ("plumbing", "Plumbing"),
    ("electrical", "Electrical"),
    ("hvac", "Heating and Cooling"),
    ("appliance", "Appliance Repair"),
    ("roofing", "Roofing"),
    ("landscaping", "Landscaping"),
    ("snow_removal", "Snow Removal"),
    ("paving", "Paving"),
    ("pest_control", "Pest Control"),
    ("pool", "Pool"),
    ("cleaning", "Cleaning"),
    ("general_contractor", "General Contractor"),
    ("home_setup", "Home Setup and Transport"),
    ("legal", "Legal"),
    ("other", "Other"),
)
TRADE_WORDS = dict(TRADES)
INSURANCE_SOON = 30  # days
SHOWS = ("all", "lapsed", "soon", "no_w9")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

VENDORS_SQL = """
SELECT v.*, v.trade::text AS trade, p.organization_name AS name, e.shortcode AS home_code,
       (SELECT string_agg(x.shortcode, ' ' ORDER BY x.shortcode)
          FROM (SELECT e2.shortcode FROM entity.entity e2 WHERE e2.id = v.home_property_id
                UNION SELECT e3.shortcode FROM service.vendor_property vp
                  JOIN entity.entity e3 ON e3.id = vp.property_id WHERE vp.vendor_id = v.id) x)
           AS serves,
       (SELECT count(*) FROM service.work_order w WHERE w.assignee = v.party_id
           AND w.assignee_kind = 'vendor') AS jobs,
       (SELECT count(*) FROM service.work_order w WHERE w.assignee = v.party_id
           AND w.assignee_kind = 'vendor' AND w.completed_at IS NULL) AS open_jobs,
       (SELECT max(w.created_at) FROM service.work_order w WHERE w.assignee = v.party_id
           AND w.assignee_kind = 'vendor') AS last_job
  FROM service.vendor v
  JOIN identity.party p ON p.id = v.party_id
  JOIN entity.entity e ON e.id = v.home_property_id
 WHERE (v.home_property_id = ANY(:p) OR EXISTS (SELECT 1 FROM service.vendor_property vp
        WHERE vp.vendor_id = v.id AND vp.property_id = ANY(:p)))
"""


def insurance_state(until: date | None, today: date) -> str:
    if until is None:
        return "none"
    if until < today:
        return "lapsed"
    return "soon" if until <= today + timedelta(days=INSURANCE_SOON) else "current"


def vendors(d, today: date, *, retired: bool = False) -> list[dict]:
    sql = VENDORS_SQL + ("" if retired else " AND v.retired_at IS NULL")
    rows = [dict(r) for r in d.rows(sql + " ORDER BY p.organization_name", p=d.team_properties)]
    for r in rows:
        r["trade_words"] = TRADE_WORDS[r["trade"]]
        r["insurance"] = insurance_state(r["insurance_until"], today)
    return rows


def _today_for(d) -> date:
    props = properties(d)
    return _today(props[0]["time_zone"]) if props else date.today()


@router.get("/vendors")
def vendors_page(request: Request, show: str = "all", trade: str = "", q: str = ""):
    show = show if show in SHOWS else "all"
    trade = trade if trade in TRADE_WORDS else ""
    with team_door(request) as d:
        ctx = _base(d, "vendors")
        today = _today_for(d)
        everyone = vendors(d, today)
        counts = {
            "all": len(everyone),
            "lapsed": sum(1 for v in everyone if v["insurance"] in ("lapsed", "none")),
            "soon": sum(1 for v in everyone if v["insurance"] == "soon"),
            "no_w9": sum(1 for v in everyone if not v["w9_on_file"]),
        }
        shown = everyone
        if show == "lapsed":
            shown = [v for v in shown if v["insurance"] in ("lapsed", "none")]
        elif show == "soon":
            shown = [v for v in shown if v["insurance"] == "soon"]
        elif show == "no_w9":
            shown = [v for v in shown if not v["w9_on_file"]]
        if trade:
            shown = [v for v in shown if v["trade"] == trade]
        needle = q.strip().casefold()
        if needle:
            shown = [
                v
                for v in shown
                if any(
                    needle in (str(x) if x is not None else "").casefold()
                    for x in (v["name"], v["trade_words"], v["phone"], v["email"])
                )
            ]
        from upp.web import views

        shown, vb = views.bar(request, d, views.VENDORS, shown)
        return page(
            request,
            "team/vendors.html",
            d,
            **ctx,
            vendors=shown,
            vb=vb,
            counts=counts,
            open_jobs=sum(v["open_jobs"] for v in everyone),
            show=show,
            trade=trade,
            q=q,
            trades=TRADES,
            regions=REGIONS,
            today=today,
            problem=request.query_params.get("problem"),
        )


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip()) if (raw or "").strip() else None
    except ValueError:
        return None


@router.post("/vendors")
async def add_vendor(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]

        def clean(k):
            return (form.get(k) or "").strip() or None

        name, trade, email = clean("name"), form.get("trade", ""), clean("email")
        contact_email, region = clean("contact_email"), clean("region")
        if (
            not name
            or trade not in TRADE_WORDS
            or (email and not EMAIL.match(email))
            or (contact_email and not EMAIL.match(contact_email))
            or (region and region not in REGION_CODES)
        ):
            return go("/team/vendors?problem=vendor#add", None)
        party = d.value(
            "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
            "VALUES ('organization', :n, :p) RETURNING id",
            n=name,
            p=prop["id"],
        )
        new = d.value(
            "INSERT INTO service.vendor (party_id, home_property_id, trade, phone, email, "
            "license_number, insurance_until, w9_on_file, fax, address_line1, address_line2, "
            "city, region, postal_code, contact_name, contact_title, contact_phone, "
            "contact_email) VALUES (:party, :p, CAST(:t AS service.vendor_trade), :ph, :em, "
            ":lic, :ins, :w9, :fax, :a1, :a2, :city, :reg, :zip, :cn, :ct, :cp, :ce) "
            "RETURNING id",
            fax=clean("fax"),
            a1=clean("address_line1"),
            a2=clean("address_line2"),
            city=clean("city"),
            reg=region,
            zip=clean("postal_code"),
            cn=clean("contact_name"),
            ct=clean("contact_title"),
            cp=clean("contact_phone"),
            ce=contact_email,
            party=party,
            p=prop["id"],
            t=trade,
            ph=clean("phone"),
            em=email,
            lic=clean("license_number"),
            ins=_day(form.get("insurance_until")),
            w9=form.get("w9_on_file") == "yes",
        )
    return go(f"/team/vendors/{new}", "vendor_added")


def _vendor_or_404(d, vendor_id: uuid.UUID, today: date) -> dict:
    row = d.row(VENDORS_SQL + " AND v.id = :v", p=d.team_properties, v=vendor_id)
    if row is None:
        raise HTTPException(404, "No such vendor at your properties.")
    v = dict(row)
    v["trade_words"] = TRADE_WORDS[v["trade"]]
    v["insurance"] = insurance_state(v["insurance_until"], today)
    return v


@router.get("/vendors/{vendor_id}")
def vendor_detail(request: Request, vendor_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "vendors")
        today = _today_for(d)
        v = _vendor_or_404(d, vendor_id, today)
        jobs = d.rows(
            "SELECT w.id, w.resident_summary, w.created_at, w.completed_at, w.scheduled, "
            "i.id AS issue_id, i.summary, e.shortcode FROM service.work_order w "
            "JOIN service.service_issue i ON i.id = w.issue_id "
            "JOIN entity.entity e ON e.id = i.property_id "
            "WHERE w.assignee = :party AND w.assignee_kind = 'vendor' "
            "AND i.property_id = ANY(:p) ORDER BY w.created_at DESC",
            party=v["party_id"],
            p=d.team_properties,
        )
        return page(
            request,
            "team/vendor.html",
            d,
            **ctx,
            v=v,
            jobs=jobs,
            calls=vendor_calls(d.session, party_id=v["party_id"], limit=10),
            mins=seconds_words,
            tz=(ctx["prop"] or {}).get("time_zone"),
            today=today,
            problem=request.query_params.get("problem"),
        )


@router.post("/vendors/{vendor_id}/insurance")
async def renew_insurance(request: Request, vendor_id: uuid.UUID):
    """Record a new certificate of insurance date, or that a W-9 has arrived."""
    back = f"/team/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        v = _vendor_or_404(d, vendor_id, _today_for(d))
        if v["retired_at"] is not None:
            return go(back + "?problem=retired")
        until = _day(form.get("insurance_until"))
        w9 = form.get("w9_on_file") == "yes" or v["w9_on_file"]
        if until is None and w9 == v["w9_on_file"]:
            return go(back + "?problem=insurance")
        d.value(
            "UPDATE service.vendor SET insurance_until = coalesce(:u, insurance_until), "
            "w9_on_file = :w WHERE id = :v RETURNING id",
            u=until,
            w=w9,
            v=vendor_id,
        )
    return go(back, "vendor_updated")


@router.post("/vendors/{vendor_id}/retire")
async def retire_vendor(request: Request, vendor_id: uuid.UUID):
    back = f"/team/vendors/{vendor_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        v = _vendor_or_404(d, vendor_id, _today_for(d))
        why = (form.get("why") or "").strip()
        if len(why) < 3 or v["retired_at"] is not None:
            return go(back + "?problem=retire")
        d.value(
            "UPDATE service.vendor SET retired_at = clock_timestamp(), retired_why = :w "
            "WHERE id = :v RETURNING id",
            w=why,
            v=vendor_id,
        )
    return go(back, "vendor_retired")
