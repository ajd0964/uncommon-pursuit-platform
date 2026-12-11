"""Households and leases of every kind: a new lease on a vacant unit, the people on it, and
its terms and charges (decision 0076; register F04.03, F04.05, F05.01, F12.04).

One form opens a household for any asset class: a home site lease, an apartment lease, a
commercial lease or a seasonal stay, with the words each class uses. The lessees may be people
or an organization; occupants are listed beside them. The rent account follows the lease type
and is opened in the books if they predate it. A draft's terms and charges can be changed in
place; once a lease is signed, a charge changes from a date and the line in force is closed,
so the ledger's history stays whole. Hotel stays have their own screens (team_stays)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.agreement import Charge, add_charge, change_charge, create_agreement
from upp.identity import invite as invitations
from upp.identity.invite import account_of
from upp.identity.service import create_organization, create_person
from upp.ledger import unit_of_work
from upp.ledger.books import ensure_account, use_books
from upp.receivables.service import _rule
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, email_of, money_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_comms import sender
from upp.web.vocab import (
    LEASE_MODE,
    LEASE_REASON,
    LEASE_WORDS,
    RENT_ACCOUNT,
    SPACE_WORDS,
    holder_word,
    lease_types_for,
)

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "portal_invited": (
            "ok",
            "Invitation sent. The link lets them choose a password, once, within seven days.",
        ),
        "lease_drafted": ("ok", "Lease drafted. Review it, then send it for signature."),
        "people_saved": ("ok", "People saved."),
        "person_added": ("ok", "Person added to the household."),
        "person_removed": ("ok", "Person taken off the household. Their history stays."),
        "terms_saved": ("ok", "Lease terms saved."),
        "charge_added": ("ok", "Charge added."),
        "charge_changed": ("ok", "Charge changed from the date given."),
        "charge_removed": ("ok", "Charge ended."),
    }
)

TERMS = [
    ("mtm", "Month to month"),
    ("6", "6 months"),
    ("12", "12 months"),
    ("18", "18 months"),
    ("24", "24 months"),
    ("36", "36 months"),
    ("60", "5 years (commercial)"),
    ("120", "10 years (commercial)"),
    ("custom", "Ends on a date I give"),
]
NOTICE = [("", "Not stated"), ("30", "30 days"), ("60", "60 days"), ("90", "90 days")]


def _ordinal(n: int) -> str:
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10 if n not in (11, 12, 13) else 0, 'th') }"


DUE_DAYS = [(str(n), f"The {_ordinal(n)}") for n in range(1, 29)]
PARTY_KINDS = [("person", "A person"), ("organization", "A company or organization")]
# Charge codes a lease may carry, each with its words and the account it bills to; None bills
# to the lease's own rent account, so a pet fee on an apartment lands in residential rent.
CHARGE_CODES = [
    ("rent", "Rent", None),
    ("lot_rent", "Lot rent", "Lot rent"),
    ("pet", "Pet rent", None),
    ("water", "Water and sewer", None),
    ("trash", "Trash", None),
    ("parking", "Parking", None),
    ("storage", "Storage", None),
    ("cam", "Common area maintenance", "Commercial base rent"),
    ("tax_recovery", "Real estate tax recovery", "Commercial base rent"),
    ("insurance_recovery", "Insurance recovery", "Commercial base rent"),
    ("other", "Other charge", None),
]
CODE_WORDS = {c: w for c, w, _ in CHARGE_CODES}
CODE_ACCOUNTS = {c: a for c, _, a in CHARGE_CODES}
REVENUE_ACCOUNTS = [
    "Lot rent",
    "Residential rent",
    "Commercial base rent",
    "Seasonal rent",
    "Rooms revenue",
    "Late fees",
    "Damage recoveries",
]
MAX_LESSEES, MAX_OCCUPANTS = 3, 6


def _prop(d) -> dict:
    from upp.web.team import properties

    props = properties(d)
    if not props:
        raise HTTPException(404, "Choose a property first.")
    return props[0]


def _vacant_rows(d, include: uuid.UUID | None = None) -> list[dict]:
    """Rentable units with no hold from today on, other than nightly rooms and amenities."""
    return [
        dict(r)
        for r in d.rows(
            "SELECT s.id, s.code, s.space_type::text AS space_type, c.name AS kind, "
            "s.occupancy_modes::text[] AS modes FROM inventory.space s LEFT JOIN "
            "inventory.space_category c ON c.id = s.category_id WHERE s.property_id = ANY(:p) "
            "AND inventory.is_rentable(s.space_type) "
            "AND s.space_type NOT IN ('amenity', 'event_space', 'hotel_room') "
            "AND s.retired_at IS NULL AND (s.id = :inc OR NOT EXISTS (SELECT 1 FROM "
            "inventory.occupancy_claim oc WHERE oc.space_id = s.id AND oc.released_at IS NULL "
            "AND (upper_inf(oc.during) OR upper(oc.during) > now()))) ORDER BY s.code",
            p=d.team_properties,
            inc=include,
        )
    ]


def _vacant_units(d, include: uuid.UUID | None = None) -> list[tuple]:
    return [
        (
            r["id"],
            f"{SPACE_WORDS.get(r['space_type'], 'Unit')} {r['code']}"
            + (f" · {r['kind']}" if r["kind"] else ""),
        )
        for r in _vacant_rows(d, include)
    ]


def _lease_types(d) -> list[tuple[str, str]]:
    """Every lease type some unit here can carry; a hotel stay has its own screens."""
    modes = set(
        d.value(
            "SELECT coalesce(array_agg(DISTINCT m), '{}') FROM inventory.space s, "
            "unnest(s.occupancy_modes::text[]) m WHERE s.property_id = ANY(:p) "
            "AND s.retired_at IS NULL",
            p=d.team_properties,
        )
        or ()
    )
    return [(t, w) for t, w in lease_types_for(modes) if t != "reservation"]


def _charge_rows(form: dict, n: int = 3) -> list[dict]:
    rows = []
    for i in range(n):
        code = form.get(f"charge_{i}_code") or ""
        amount = form.get(f"charge_{i}_amount") or ""
        if not code and not amount.strip():
            continue
        if code not in {c for c, *_ in CHARGE_CODES}:
            raise Refused("Choose each additional charge from the list.")
        rows.append(
            {
                "code": code,
                "amount": money_of(
                    form, f"charge_{i}_amount", f"{CODE_WORDS[code].lower()} amount", required=True
                ),
                "account": form.get(f"charge_{i}_account") or "",
            }
        )
    return rows


def _people(form: dict, prefix: str, n: int, *, organizations: bool) -> list[dict]:
    out = []
    for i in range(n):
        kind = form.get(f"{prefix}_{i}_kind") or "person"
        given = text_of(form, f"{prefix}_{i}_given", 80)
        family = text_of(form, f"{prefix}_{i}_family", 80)
        org = text_of(form, f"{prefix}_{i}_org", 160)
        email = email_of(form, f"{prefix}_{i}_email")
        phone = text_of(form, f"{prefix}_{i}_phone", 30)
        if organizations and kind == "organization":
            if not org:
                if email or phone:
                    raise Refused("Please give the organization's name.")
                continue
            out.append({"kind": kind, "org": org, "email": email, "phone": phone})
        else:
            if not (given or family):
                if email or phone:
                    raise Refused("Please give each person's name.")
                continue
            if not (given and family):
                raise Refused("Please give each person's first and last name.")
            out.append(
                {"kind": "person", "given": given, "family": family, "email": email, "phone": phone}
            )
    return out


def _add_contacts(d, party: uuid.UUID, email: str | None, phone: str | None) -> None:
    for channel, value in (("email", email), ("voice", phone)):
        if value:
            d.session.execute(
                text(
                    "INSERT INTO identity.contact_point (party_id, channel, value) VALUES "
                    "(:p, CAST(:c AS identity.channel), :v) ON CONFLICT DO NOTHING"
                ),
                {"p": party, "c": channel, "v": value},
            )


def _ensure_accounts(request, property_id: uuid.UUID, names: set[str]) -> None:
    with unit_of_work(request.app.state.ledger) as ls:
        books = use_books(ls, property_id)
        for name in names:
            ensure_account(ls, books, name)


def _reference(d, property_id) -> str:
    code = d.value("SELECT shortcode FROM entity.entity WHERE id = :p", p=property_id) or "L"
    n = d.value("SELECT count(*) FROM agreement.agreement WHERE property_id = :p", p=property_id)
    while True:
        n += 1
        ref = f"{code}-{n:05d}"
        if not d.value(
            "SELECT 1 FROM agreement.agreement WHERE property_id = :p AND reference = :r",
            p=property_id,
            r=ref,
        ):
            return ref


def _new_page(request, d, *, problem=None, f=None, status=200):
    types = _lease_types(d)
    resp = page(
        request,
        "team/lease_new.html",
        d,
        **_base(d, "residents"),
        units=_vacant_units(d),
        lease_types=types,
        holder=holder_word(types[0][0] if types else "lot_lease"),
        terms=TERMS,
        notice=NOTICE,
        due_days=DUE_DAYS,
        party_kinds=PARTY_KINDS,
        charge_codes=[(c, w) for c, w, _ in CHARGE_CODES],
        accounts=[(a, a) for a in REVENUE_ACCOUNTS],
        lessee_slots=range(MAX_LESSEES),
        occupant_slots=range(4),
        charge_slots=range(3),
        today=date.today().isoformat(),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


def _open_prospect(d, prospect_id) -> dict | None:
    if not prospect_id:
        return None
    try:
        pid = uuid.UUID(str(prospect_id))
    except ValueError:
        return None
    row = d.row(
        "SELECT x.id, x.party_id, x.category_id, x.desired_on, p.given_name, p.family_name, "
        "(SELECT value FROM identity.contact_point c WHERE c.party_id = p.id AND c.channel = "
        "'email' AND c.retired_at IS NULL ORDER BY created_at LIMIT 1) AS email, "
        "(SELECT value FROM identity.contact_point c WHERE c.party_id = p.id AND c.channel = "
        "'voice' AND c.retired_at IS NULL ORDER BY created_at LIMIT 1) AS phone "
        "FROM leasing.prospect x JOIN identity.party p ON p.id = x.party_id WHERE x.id = :i "
        "AND x.property_id = ANY(:p) AND x.stage NOT IN ('leased', 'lost')",
        i=pid,
        p=d.team_properties,
    )
    return dict(row) if row else None


@router.get("/households/new")
def new_household(
    request: Request, space: uuid.UUID | None = None, prospect: uuid.UUID | None = None
):
    with team_door(request) as d:
        f = {"space_id": str(space)} if space else {}
        x = _open_prospect(d, prospect)
        if x:
            f |= {
                "prospect_id": str(x["id"]),
                "lessee_0_given": x["given_name"],
                "lessee_0_family": x["family_name"],
                "lessee_0_email": x["email"] or "",
                "lessee_0_phone": x["phone"] or "",
                "starts_on": x["desired_on"].isoformat() if x["desired_on"] else "",
            }
        return _new_page(request, d, f=f)


def _months_after(start: date, months: int) -> date:
    y, m = divmod(start.month - 1 + months, 12)
    year, month = start.year + y, m + 1
    day = min(
        start.day,
        [
            31,
            29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28,
            31,
            30,
            31,
            30,
            31,
            31,
            30,
            31,
            30,
            31,
        ][month - 1],
    )
    return date(year, month, day)


@router.post("/households")
async def add_household(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            space = form.get("space_id") or ""
            unit = next((u for u in _vacant_rows(d) if str(u["id"]) == space), None)
            if unit is None:
                raise Refused("Choose a vacant unit from the list.")
            lease_type = form.get("lease_type") or ""
            if lease_type not in dict(_lease_types(d)):
                raise Refused("Choose the kind of lease.")
            if LEASE_MODE[lease_type] not in (unit["modes"] or ()):
                raise Refused(
                    f"That unit is not set up for a {LEASE_WORDS[lease_type].lower()}. "
                    "Choose another unit, or change the unit's type first."
                )
            lessees = _people(form, "lessee", MAX_LESSEES, organizations=True)
            if not lessees:
                raise Refused(f"Please give at least one {holder_word(lease_type).lower()}.")
            occupants = _people(form, "occupant", MAX_OCCUPANTS, organizations=False)
            starts = day_of(form, "starts_on", "first day", required=True)
            term = form.get("term") or "mtm"
            if term not in dict(TERMS):
                raise Refused("Choose the term.")
            if term == "mtm":
                ends = None
            elif term == "custom":
                last = day_of(form, "ends_on", "last day", required=True)
                if last < starts:
                    raise Refused("The last day comes before the first.")
                ends = last + timedelta(days=1)
            else:
                ends = _months_after(starts, int(term))
            rent = money_of(form, "rent", "rent", required=True)
            due = int(form.get("due_day") or 1)
            if not 1 <= due <= 28:
                raise Refused("Choose the day rent is due.")
            deposit = money_of(form, "deposit", "deposit")
            notice = form.get("notice_days") or ""
            if notice not in dict(NOTICE):
                raise Refused("Choose the notice period.")
            if deposit:
                cap = _rule(
                    d.session.connection(),
                    prop.get("jurisdiction")
                    or d.value(
                        "SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p",
                        p=prop["id"],
                    ),
                    "deposit.max_months_rent",
                    starts,
                )
                if cap is not None and deposit > Decimal(str(cap["months"])) * rent:
                    raise Refused(
                        f"The deposit is more than {cap['months']} months' rent, the most the "
                        "law here allows."
                    )
            rent_account = RENT_ACCOUNT[lease_type]
            charges = [
                Charge(
                    "rent" if lease_type != "lot_lease" else "lot_rent",
                    LEASE_WORDS[lease_type].replace(" Lease", "") + " rent"
                    if lease_type != "lot_lease"
                    else "Lot rent",
                    rent,
                    rent_account,
                    due_day=due,
                )
            ]
            accounts = {rent_account}
            for c in _charge_rows(form):
                account = (
                    c["account"]
                    if c["account"] in REVENUE_ACCOUNTS
                    else (CODE_ACCOUNTS[c["code"]] or rent_account)
                )
                charges.append(
                    Charge(c["code"], CODE_WORDS[c["code"]], c["amount"], account, due_day=due)
                )
                accounts.add(account)
            if deposit:
                charges.append(
                    Charge(
                        "security_deposit",
                        "Security deposit",
                        deposit,
                        "Security deposits held",
                        frequency="one_time",
                        due_day=None,
                    )
                )
            # The books are opened by the ledger's own writer; a later failure leaves only
            # standard accounts opened, which is harmless.
            _ensure_accounts(request, prop["id"], accounts)
            prospect = _open_prospect(d, form.get("prospect_id"))
            with attempt(d):
                ids = []
                for n, p in enumerate(lessees):
                    if n == 0 and prospect and p["kind"] == "person":
                        # The prospect becomes the lessee: one person on the register.
                        d.session.execute(
                            text(
                                "UPDATE identity.party SET given_name = :g, family_name = :f "
                                "WHERE id = :p"
                            ),
                            {"g": p["given"], "f": p["family"], "p": prospect["party_id"]},
                        )
                        if (
                            p.get("email") != prospect["email"]
                            or p.get("phone") != prospect["phone"]
                        ):
                            _add_contacts(d, prospect["party_id"], p.get("email"), p.get("phone"))
                        ids.append(prospect["party_id"])
                        continue
                    pid = (
                        create_organization(d.session, p["org"], registered_at=prop["id"])
                        if p["kind"] == "organization"
                        else create_person(
                            d.session, p["given"], p["family"], registered_at=prop["id"]
                        )
                    )
                    _add_contacts(d, pid, p.get("email"), p.get("phone"))
                    ids.append(pid)
                occ = []
                for p in occupants:
                    pid = create_person(
                        d.session, p["given"], p["family"], registered_at=prop["id"]
                    )
                    _add_contacts(d, pid, p.get("email"), p.get("phone"))
                    occ.append(pid)
                aid = create_agreement(
                    d.session,
                    agreement_type=lease_type,
                    claim_reason=LEASE_REASON[lease_type],
                    property_id=prop["id"],
                    issuing_entity_id=prop["id"],
                    reference=_reference(d, prop["id"]),
                    space_id=uuid.UUID(space),
                    lessees=ids,
                    occupants=occ,
                    starts_on=starts,
                    ends_on=ends,
                    charges=charges,
                    notice_days=int(notice) if notice else None,
                )
                if prospect:
                    d.session.execute(
                        text(
                            "UPDATE leasing.prospect SET stage = 'leased', agreement_id = :a "
                            "WHERE id = :i"
                        ),
                        {"a": aid, "i": prospect["id"]},
                    )
                    d.session.execute(
                        text(
                            "INSERT INTO leasing.prospect_activity (prospect_id, kind, body, "
                            "recorded_by) VALUES (:i, 'stage', 'Lease drafted', (SELECT "
                            "concat_ws(' ', given_name, family_name) FROM identity.party "
                            "WHERE id = :me))"
                        ),
                        {"i": prospect["id"], "me": d.party_id},
                    )
                for pid in ids + occ:
                    d.session.execute(
                        text(
                            "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
                            "SELECT :p, 'resident', :e, tstzrange(now(), NULL) WHERE NOT EXISTS "
                            "(SELECT 1 FROM identity.party_role WHERE party_id = :p AND role = "
                            "'resident' AND entity_id = :e AND valid @> now())"
                        ),
                        {"p": pid, "e": prop["id"]},
                    )
        except Refused as why:
            return _new_page(request, d, problem=str(why), f=form, status=422)
        return go(f"/team/residents/{aid}", "lease_drafted")


# The people on a household ---------------------------------------------------------------


def _household(d, agreement_id: uuid.UUID) -> dict:
    row = d.row(
        "SELECT a.id, a.reference, a.type::text AS type, a.status::text AS status, "
        "a.property_id FROM agreement.agreement a WHERE a.id = :a AND a.property_id = ANY(:p)",
        a=agreement_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such household under your access.")
    return dict(row)


def _parties(d, agreement_id):
    rows = [
        dict(r)
        for r in d.rows(
            "SELECT ap.id AS link_id, ap.role::text AS role, lower(ap.valid) AS since, "
            "upper(ap.valid) AS until, p.id, p.kind::text AS kind, p.given_name, p.family_name, "
            "p.preferred_name, p.organization_name FROM agreement.agreement_party ap JOIN "
            "identity.party p ON p.id = ap.party_id WHERE ap.agreement_id = :a "
            "ORDER BY upper_inf(ap.valid) DESC, ap.role, ap.id",
            a=agreement_id,
        )
    ]
    for r in rows:
        r["account"] = account_of(d.session, r["id"]) if r["kind"] != "organization" else None
        r["contacts"] = {
            c["channel"]: c["value"]
            for c in d.rows(
                "SELECT channel::text AS channel, value FROM identity.contact_point WHERE "
                "party_id = :p AND retired_at IS NULL ORDER BY created_at",
                p=r["id"],
            )
        }
    return rows


def _people_page(request, d, agreement_id, *, problem=None, status=200):
    a = _household(d, agreement_id)
    resp = page(
        request,
        "team/household_people.html",
        d,
        **_base(d, "residents"),
        a=a,
        holder=holder_word(a["type"]),
        parties=_parties(d, agreement_id),
        roles=[("occupant", "Occupant"), ("guarantor", "Guarantor"), ("payer", "Payer")],
        today=date.today().isoformat(),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/residents/{agreement_id}/people")
def people(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        return _people_page(request, d, agreement_id)


@router.post("/residents/{agreement_id}/people/{party_id}/invite")
async def invite_person(request: Request, agreement_id: uuid.UUID, party_id: uuid.UUID):
    """A resident portal sign-in for a person on the household (decision 0082): the link to
    choose a password goes to their email on file, so a new lease can be signed in the
    portal. The team never knows the password."""
    with team_door(request) as d:
        await form_of(request, d)
        a = _household(d, agreement_id)
        p = next((x for x in _parties(d, agreement_id) if x["id"] == party_id), None)
        if p is None or p["until"] is not None:
            raise HTTPException(404, "That person is not on this household.")
        if p["kind"] == "organization":
            return _people_page(
                request,
                d,
                agreement_id,
                problem="A company signs in through the people who act for it. Add them "
                "to the household, then invite them.",
                status=422,
            )
        try:
            with attempt(d):
                invitations.invite(
                    d.session,
                    party=party_id,
                    email=p["contacts"].get("email") or "",
                    door="resident",
                    given_name=p["preferred_name"] or p["given_name"] or "",
                    place=d.value(
                        "SELECT coalesce(display_name, legal_name) FROM entity.entity "
                        "WHERE id = :e",
                        e=a["property_id"],
                    ),
                    property_id=a["property_id"],
                    by_party=d.party_id,
                    now=datetime.now(UTC),
                    sender=sender(request),
                    base_url=str(request.base_url).rstrip("/"),
                )
        except (Refused, invitations.Refused) as why:
            return _people_page(request, d, agreement_id, problem=str(why), status=422)
    return go(f"/team/residents/{agreement_id}/people", "portal_invited")


@router.post("/residents/{agreement_id}/people/{party_id}")
async def save_person(request: Request, agreement_id: uuid.UUID, party_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        _household(d, agreement_id)
        if party_id not in {p["id"] for p in _parties(d, agreement_id)}:
            raise HTTPException(404, "That person is not on this household.")
        try:
            kind = d.value("SELECT kind::text FROM identity.party WHERE id = :p", p=party_id)
            email = email_of(form, "email")
            phone = text_of(form, "phone", 30)
            with attempt(d):
                if kind == "organization":
                    d.session.execute(
                        text("UPDATE identity.party SET organization_name = :o WHERE id = :p"),
                        {"o": need(form, "org", "organization's name", 160), "p": party_id},
                    )
                else:
                    d.session.execute(
                        text(
                            "UPDATE identity.party SET given_name = :g, family_name = :f, "
                            "preferred_name = :n WHERE id = :p"
                        ),
                        {
                            "g": need(form, "given", "first name", 80),
                            "f": need(form, "family", "last name", 80),
                            "n": text_of(form, "preferred", 80),
                            "p": party_id,
                        },
                    )
                for channel, value in (("email", email), ("voice", phone)):
                    current = d.value(
                        "SELECT value FROM identity.contact_point WHERE party_id = :p AND "
                        "channel::text = :c AND retired_at IS NULL ORDER BY created_at LIMIT 1",
                        p=party_id,
                        c=channel,
                    )
                    if current == value:
                        continue
                    d.session.execute(
                        text(
                            "UPDATE identity.contact_point SET retired_at = clock_timestamp() "
                            "WHERE party_id = :p AND channel::text = :c AND retired_at IS NULL"
                        ),
                        {"p": party_id, "c": channel},
                    )
                    if value:
                        _add_contacts(
                            d, party_id, *((value, None) if channel == "email" else (None, value))
                        )
        except Refused as why:
            return _people_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/people", "people_saved")


@router.post("/residents/{agreement_id}/people")
async def add_person(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _household(d, agreement_id)
        try:
            role = form.get("role") or "occupant"
            if role not in ("occupant", "guarantor", "payer"):
                raise Refused("Choose how they are on the household.")
            found = _people({**form, "new_0_kind": "person"}, "new", 1, organizations=False)
            if not found:
                raise Refused("Please give their first and last name.")
            since = day_of(form, "since", "date they joined") or date.today()
            with attempt(d):
                pid = create_person(
                    d.session, found[0]["given"], found[0]["family"], registered_at=a["property_id"]
                )
                _add_contacts(d, pid, found[0]["email"], found[0]["phone"])
                d.session.execute(
                    text(
                        "INSERT INTO agreement.agreement_party (agreement_id, party_id, role, "
                        "valid) VALUES (:a, :p, CAST(:r AS agreement.party_role), "
                        "daterange(:s, NULL))"
                    ),
                    {"a": agreement_id, "p": pid, "r": role, "s": since},
                )
        except Refused as why:
            return _people_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/people", "person_added")


@router.post("/residents/{agreement_id}/people/{link_id}/remove")
async def remove_person(request: Request, agreement_id: uuid.UUID, link_id: uuid.UUID):
    """An occupant, guarantor or payer leaves the household as of a date. A lessee leaves by
    an amendment to the lease, never here."""
    with team_door(request) as d:
        form = await form_of(request, d)
        _household(d, agreement_id)
        try:
            last = day_of(form, "last_day", "last day") or date.today()
            with attempt(d):
                done = d.session.execute(
                    text(
                        "UPDATE agreement.agreement_party SET valid = daterange(lower(valid), "
                        ":u) WHERE id = :l AND agreement_id = :a AND role <> 'lessee' "
                        "AND upper_inf(valid) AND lower(valid) <= :last"
                    ),
                    {"l": link_id, "a": agreement_id, "u": last + timedelta(days=1), "last": last},
                ).rowcount
                if not done:
                    raise Refused("A lessee leaves only by an amendment to the lease.")
        except Refused as why:
            return _people_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/people", "person_removed")


# Lease terms and charges -------------------------------------------------------------------


def _terms(d, agreement_id):
    return d.row(
        "SELECT tv.id, tv.version, lower(tv.term) AS starts_on, upper(tv.term) AS ends_before, "
        "tv.month_to_month, tv.notice_days FROM agreement.current_version(:a) cv JOIN "
        "agreement.term_version tv ON tv.id = cv.id",
        a=agreement_id,
    )


def _charges(d, agreement_id):
    return d.rows(
        "SELECT id, code, description, amount, frequency::text AS frequency, due_day, "
        "ledger_account, lower(effective) AS since, upper(effective) AS until FROM "
        "agreement.charge_schedule WHERE agreement_id = :a ORDER BY upper_inf(effective) DESC, "
        "lower(effective) DESC, code",
        a=agreement_id,
    )


def _terms_page(request, d, agreement_id, *, problem=None, status=200):
    a = _household(d, agreement_id)
    t = _terms(d, agreement_id)
    resp = page(
        request,
        "team/lease_terms.html",
        d,
        **_base(d, "residents"),
        a=a,
        t=t,
        last_day=(t["ends_before"] - timedelta(days=1)) if t and t["ends_before"] else None,
        charges=_charges(d, agreement_id),
        draft=a["status"] == "draft",
        notice=NOTICE,
        due_days=DUE_DAYS,
        one_day=timedelta(days=1),
        charge_codes=[(c, w) for c, w, _ in CHARGE_CODES],
        accounts=[(x, x) for x in REVENUE_ACCOUNTS],
        lease_words=LEASE_WORDS.get(a["type"], "Lease"),
        today=date.today().isoformat(),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/residents/{agreement_id}/lease/terms")
def lease_terms(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        return _terms_page(request, d, agreement_id)


@router.post("/residents/{agreement_id}/lease/terms")
async def save_terms(request: Request, agreement_id: uuid.UUID):
    """A draft's dates and notice change in place; a signed lease changes by renewal."""
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _household(d, agreement_id)
        try:
            if a["status"] != "draft":
                raise Refused("A signed lease's term changes by renewal or amendment.")
            starts = day_of(form, "starts_on", "first day", required=True)
            last = day_of(form, "last_day", "last day")
            if last and last < starts:
                raise Refused("The last day comes before the first.")
            notice = form.get("notice_days") or ""
            if notice not in dict(NOTICE):
                raise Refused("Choose the notice period.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE agreement.term_version SET term = daterange(:s, :e), "
                        "month_to_month = :m, notice_days = :n WHERE id = (SELECT id FROM "
                        "agreement.current_version(:a))"
                    ),
                    {
                        "s": starts,
                        "e": last + timedelta(days=1) if last else None,
                        "m": last is None,
                        "n": int(notice) if notice else None,
                        "a": agreement_id,
                    },
                )
                d.session.execute(
                    text(
                        "UPDATE agreement.charge_schedule SET effective = CASE WHEN "
                        "upper_inf(effective) THEN daterange(:s, NULL) ELSE "
                        "daterange(CAST(:s AS date) - 1, :s) END WHERE agreement_id = :a"
                    ),
                    {"s": starts, "a": agreement_id},
                )
                tz_start = d.value(
                    "SELECT (CAST(:s AS date)::timestamp AT TIME ZONE pp.time_zone) FROM "
                    "inventory.property_profile pp WHERE pp.entity_id = :p",
                    s=starts,
                    p=a["property_id"],
                )
                d.session.execute(
                    text(
                        "UPDATE inventory.occupancy_claim c SET during = tstzrange(:f, "
                        "upper(c.during), '[)') FROM agreement.agreement_space s WHERE "
                        "s.claim_id = c.id AND s.agreement_id = :a"
                    ),
                    {"f": tz_start, "a": agreement_id},
                )
        except Refused as why:
            return _terms_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/lease/terms", "terms_saved")


@router.post("/residents/{agreement_id}/lease/charges")
async def add_lease_charge(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _household(d, agreement_id)
        try:
            code = form.get("code") or ""
            if code not in {c for c, *_ in CHARGE_CODES}:
                raise Refused("Choose the charge from the list.")
            account = form.get("account") or ""
            if account not in REVENUE_ACCOUNTS:
                raise Refused("Choose the account the charge bills to.")
            amount = money_of(form, "amount", "amount", required=True)
            due = int(form.get("due_day") or 1)
            t = _terms(d, agreement_id)
            since = (
                t["starts_on"]
                if a["status"] == "draft"
                else day_of(form, "since", "first day it applies", required=True)
            )
            if d.value(
                "SELECT 1 FROM agreement.charge_schedule WHERE agreement_id = :a AND code = :c "
                "AND upper_inf(effective)",
                a=agreement_id,
                c=code,
            ):
                raise Refused("That charge is already on the lease. Change its amount instead.")
            _ensure_accounts(request, a["property_id"], {account})
            with attempt(d):
                add_charge(
                    d.session,
                    agreement_id,
                    Charge(code, CODE_WORDS[code], amount, account, due_day=due),
                    starts_on=since,
                )
        except Refused as why:
            return _terms_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/lease/terms", "charge_added")


@router.post("/residents/{agreement_id}/lease/charges/{charge_id}")
async def change_lease_charge(request: Request, agreement_id: uuid.UUID, charge_id: uuid.UUID):
    """On a draft the amount changes in place; on a signed lease the line in force closes the
    day before the new amount starts."""
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _household(d, agreement_id)
        try:
            c = d.row(
                "SELECT code, amount FROM agreement.charge_schedule WHERE id = :i AND "
                "agreement_id = :a AND upper_inf(effective)",
                i=charge_id,
                a=agreement_id,
            )
            if c is None:
                raise Refused("That charge has ended.")
            amount = money_of(form, "amount", "amount", required=True)
            due = form.get("due_day") or ""
            with attempt(d):
                if a["status"] == "draft":
                    d.session.execute(
                        text(
                            "UPDATE agreement.charge_schedule SET amount = :m, due_day = "
                            "CASE WHEN frequency = 'monthly' THEN coalesce(:d, due_day) END "
                            "WHERE id = :i"
                        ),
                        {"m": amount, "d": int(due) if due else None, "i": charge_id},
                    )
                else:
                    since = day_of(form, "since", "first day of the new amount", required=True)
                    change_charge(
                        d.session,
                        agreement_id,
                        c["code"],
                        amount,
                        from_date=since,
                        reason=text_of(form, "reason", 200) or "rate change",
                    )
        except Refused as why:
            return _terms_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/lease/terms", "charge_changed")


@router.post("/residents/{agreement_id}/lease/charges/{charge_id}/remove")
async def end_lease_charge(request: Request, agreement_id: uuid.UUID, charge_id: uuid.UUID):
    """On a draft the line is closed before the lease begins, so it never bills; on a signed
    lease it ends on the day given."""
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _household(d, agreement_id)
        try:
            last = (
                None
                if a["status"] == "draft"
                else day_of(form, "last_day", "last day it applies", required=True)
            )
            with attempt(d):
                if last is None:
                    t = _terms(d, agreement_id)
                    upto = t["starts_on"]
                    d.session.execute(
                        text(
                            "UPDATE agreement.charge_schedule SET effective = "
                            "daterange(CAST(:s AS date) - 1, :s) WHERE id = :i "
                            "AND agreement_id = :a"
                        ),
                        {"s": upto, "i": charge_id, "a": agreement_id},
                    )
                else:
                    d.session.execute(
                        text(
                            "UPDATE agreement.charge_schedule SET effective = "
                            "daterange(lower(effective), :u) WHERE id = :i AND agreement_id = :a "
                            "AND upper_inf(effective)"
                        ),
                        {"u": last + timedelta(days=1), "i": charge_id, "a": agreement_id},
                    )
        except Refused as why:
            return _terms_page(request, d, agreement_id, problem=str(why), status=422)
        return go(f"/team/residents/{agreement_id}/lease/terms", "charge_removed")
