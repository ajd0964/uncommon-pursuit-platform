"""A synthetic Kingsbrook for showing the doors: every name, figure and request is invented.

Builds the community the way the real one was built: a month-end pull in Rent Manager's
shapes goes through the conversion (decision 0010), so the demonstration starts where the
Kingsbrook MVP+ starts, with every lease a draft. It then gives the synthetic residents
names, opens sign-ins for a team member and a few residents, signs a handful of leases
through the real signing path, and reports some service requests.

    UPP_ENV=development uv run python -m upp.web.demo

Refuses to run outside development and test. Sign in afterwards with the logins printed.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.access.store import assign_role
from upp.agreement.signing import send_lease, sign_lease, signing_packet
from upp.benchmark import service as bench
from upp.config import environment
from upp.conversion import convert, load_pull
from upp.db import make_engine
from upp.digest import demo as digest_demo
from upp.entity.models import EntityKind
from upp.entity.service import create_entity, record_ownership
from upp.frontdesk import demo as frontdesk_demo
from upp.identity.service import create_account, create_person, grant_role, sign_in
from upp.ledger import ledger_engine
from upp.ledger.books import use_books
from upp.ledger.engine import unit_of_work
from upp.market import service as market
from upp.reputation import service as reputation
from upp.service.service import assign, plan_punch_list, report_issue
from upp.survey import poll as polls
from upp.survey import service as surveys
from upp.web.core import transaction

AS_OF = date(2026, 11, 30)
SHORTCODE = "KBX"
PASSWORD = "welcome home to kingsbrook"

GIVEN = [
    "Maria",
    "James",
    "Linda",
    "Robert",
    "Patricia",
    "Michael",
    "Barbara",
    "William",
    "Elizabeth",
    "David",
    "Jennifer",
    "Richard",
    "Susan",
    "Joseph",
    "Jessica",
    "Thomas",
    "Sarah",
    "Charles",
    "Karen",
    "Daniel",
    "Nancy",
    "Matthew",
    "Lisa",
    "Anthony",
    "Betty",
    "Mark",
    "Sandra",
    "Donald",
    "Ashley",
    "Steven",
    "Kimberly",
    "Paul",
    "Donna",
    "Andrew",
    "Emily",
    "Joshua",
    "Carol",
    "Kenneth",
    "Michelle",
    "Kevin",
    "Amanda",
    "Brian",
    "Melissa",
    "George",
    "Deborah",
    "Timothy",
    "Stephanie",
    "Ronald",
    "Rebecca",
    "Jason",
    "Laura",
    "Edward",
    "Helen",
    "Jeffrey",
    "Sharon",
    "Ryan",
    "Cynthia",
    "Jacob",
    "Kathleen",
    "Gary",
    "Amy",
    "Nicholas",
    "Shirley",
    "Eric",
    "Angela",
    "Jonathan",
    "Anna",
    "Stephen",
    "Ruth",
    "Larry",
    "Brenda",
    "Justin",
    "Pamela",
    "Scott",
    "Nicole",
    "Brandon",
    "Katherine",
    "Benjamin",
    "Samantha",
    "Samuel",
    "Christine",
    "Gregory",
    "Emma",
    "Alexander",
    "Catherine",
    "Frank",
    "Debra",
    "Patrick",
    "Virginia",
    "Raymond",
    "Rachel",
    "Jack",
    "Carolyn",
    "Dennis",
    "Janet",
    "Jerry",
    "Maria",
    "Tyler",
    "Heather",
    "Aaron",
    "Diane",
    "Jose",
    "Julie",
    "Adam",
    "Joyce",
    "Nathan",
    "Victoria",
]
FAMILY = [
    "Alvarez",
    "Bennett",
    "Carter",
    "Delgado",
    "Ellis",
    "Foster",
    "Garcia",
    "Hughes",
    "Ingram",
    "Jensen",
    "Keller",
    "Lawson",
    "Morales",
    "Nguyen",
    "Owens",
    "Patel",
    "Quinn",
    "Ramirez",
    "Sullivan",
    "Turner",
    "Underwood",
    "Vasquez",
    "Walsh",
    "Young",
    "Zimmerman",
    "Abbott",
    "Brooks",
    "Castillo",
    "Dawson",
    "Everett",
    "Fleming",
    "Grant",
    "Harper",
    "Iverson",
    "Jordan",
    "Kowalski",
    "Lindqvist",
    "Mendoza",
    "Novak",
    "Ortega",
    "Park",
    "Reyes",
    "Santos",
    "Thornton",
    "Vance",
    "Whitaker",
    "Archer",
    "Blake",
    "Chen",
    "Dunn",
    "Espinoza",
    "Fitzgerald",
    "Gallagher",
    "Hayes",
    "Kim",
    "Larsen",
    "Murphy",
    "Nash",
    "O'Brien",
    "Pruitt",
    "Rhodes",
    "Shaw",
    "Tate",
    "Valdez",
    "Wells",
]


def _write(folder: Path, name: str, data) -> None:
    (folder / name).write_text(json.dumps(data))


def synthetic_pull(
    folder: Path,
    rng: random.Random,
    sites: int = 233,
    occupied: int = 214,
    name: str = "Kingsbrook Estates",
    base_rent: float = 612.0,
):
    """A month-end pull in Rent Manager's shapes, wholly invented."""
    t = AS_OF.isoformat()
    scale = sites / 233
    _write(folder, "properties.json", [{"Name": name}])
    _write(
        folder,
        "unittypes.json",
        [{"UnitTypeID": 1, "Name": "Single section"}, {"UnitTypeID": 2, "Name": "Multi section"}],
    )
    _write(
        folder,
        "units_all.json",
        [
            {"UnitID": u, "Name": f"{u:03d}", "UnitTypeID": 1 if u % 3 else 2}
            for u in range(1, sites + 1)
        ],
    )
    taken = sorted(rng.sample(range(1, sites + 1), occupied))
    leases, roll, aged, deposits = [], [], [], []
    for n, unit in enumerate(taken):
        tenant, display = 1000 + n, 500 + n
        move_in = date(2004, 1, 1) + timedelta(
            days=rng.randrange(0, (AS_OF - date(2004, 1, 1)).days)
        )
        leases.append(
            {"TenantID": tenant, "Leases": [{"UnitID": unit, "MoveInDate": f"{move_in}T00:00:00"}]}
        )
        rent = base_rent if unit % 3 else round(base_rent * 1.125, 2)
        roll.append({"CustomerID": tenant, "CustomerDisplayID": display, "ct2": rent, "ct73": 11.0})
        if rng.random() < 0.16:
            owed = rng.choice([rent + 11, rent + 11, 2 * (rent + 11), 75.0, 150.0, 311.5])
            aged.append(
                {
                    "AccountsAccountID": tenant,
                    "CustomersCustomerDisplayID": display,
                    "TotalLeft": owed,
                }
            )
        elif rng.random() < 0.04:
            aged.append(
                {
                    "AccountsAccountID": tenant,
                    "CustomersCustomerDisplayID": display,
                    "TotalLeft": -50.0,
                }
            )
        if rng.random() < 0.7:
            deposits.append(
                {"AccountsAccountID": tenant, "CustomersCustomerDisplayID": display, "Held": rent}
            )
    aged.append({"AccountsAccountID": 999, "CustomersCustomerDisplayID": 499, "TotalLeft": 420.0})
    _write(folder, "tenants_kb_current_leases.json", leases)
    _write(
        folder,
        "chargetypes.json",
        [
            {"ChargeTypeID": 2, "Name": "RC-L", "GLAccountID": 400},
            {"ChargeTypeID": 73, "Name": "TRASH", "GLAccountID": 430},
        ],
    )
    _write(
        folder,
        "glaccounts_all.json",
        [
            {"GLAccountID": 400, "Reference": "400.01", "Name": "Rental Income"},
            {"GLAccountID": 430, "Reference": "450.50", "Name": "Waste/Trash Removal"},
        ],
    )
    _write(folder, f"report67_RentRoll_{t}.json", {"Grid1": roll})
    _write(folder, f"report78_AgedReceivables_{t}.json", {"Grid1": aged})
    _write(folder, f"report83_securitydeposit_{t}.json", {"Grid1": deposits})
    ar = round(sum(a["TotalLeft"] for a in aged), 2)
    dep = round(sum(d["Held"] for d in deposits), 2)
    bank, income, trash = (
        round(184_250.00 * scale, 2),
        round(1_496_310.00 * scale, 2),
        round(25_740.00 * scale, 2),
    )
    equity = round(bank + ar - dep - income - trash, 2)

    def tb(name, kind, amount):
        return {
            "GLAccountName": name,
            "GLAccountTypeName": kind,
            "Debit": amount if amount > 0 else 0.0,
            "Credit": -amount if amount < 0 else 0.0,
        }

    _write(
        folder,
        f"trialbalance_163_{t}.json",
        {
            "Grid1": [
                tb("100.03 Operating Bank", "Bank", bank),
                tb("110 Accounts Receivable", "Accounts Receivable", ar),
                tb("240 Tenant Deposits", "Other Current Liability", -dep),
                tb("301 Retained Earnings", "Equity", -equity),
                tb("400.01 Rental Income", "Income", -income),
                tb("450.50 Waste/Trash Removal", "Income", -trash),
            ]
        },
    )


def _account(s: Session, party, login: str, role: str, entity) -> None:
    acct = create_account(s, party, login, PASSWORD)
    # Demonstration accounts sign in with a password alone; real ones keep the second factor.
    s.execute(
        text("UPDATE identity.user_account SET mfa_required = false WHERE id = :a"), {"a": acct}
    )


# Invented street names, so home site walks go street by street (decision 0023).
STREETS = (
    "Aspen Way",
    "Birch Lane",
    "Cedar Court",
    "Dogwood Drive",
    "Elm Street",
    "Fir Circle",
    "Hawthorn Lane",
    "Juniper Way",
    "Laurel Court",
    "Maple Drive",
    "Oak Street",
    "Willow Lane",
)


def _contacts(s: Session, prop) -> None:
    """Invented phone numbers and emails for the people on leases (decision 0025).

    Numbers are in the 555-0100 to 555-0199 block kept for fiction; emails are on the
    reserved example domain. Every seventh person has a landline only, so the console can
    show a household that cannot take a text.
    """
    people = s.execute(
        text(
            "SELECT DISTINCT p.id, p.given_name, p.family_name FROM identity.party p "
            "JOIN agreement.agreement_party ap ON ap.party_id = p.id "
            "JOIN agreement.agreement a ON a.id = ap.agreement_id "
            "WHERE a.property_id = :p ORDER BY p.id"
        ),
        {"p": prop},
    ).all()
    for n, person in enumerate(people):
        number = f"(313) 555-01{n % 100:02d}"
        channels = ["voice"] if n % 7 == 6 else ["voice", "sms"]
        rows = [(c, number) for c in channels]
        if n % 5 != 4:
            handle = f"{person.given_name}.{person.family_name}.{n}".lower()
            handle = "".join(ch for ch in handle if ch.isalnum() or ch == ".")
            rows.append(("email", f"{handle}@resident.example"))
        for channel, value in rows:
            s.execute(
                text(
                    "INSERT INTO identity.contact_point (party_id, channel, value) "
                    "VALUES (:p, CAST(:c AS identity.channel), :v)"
                ),
                {"p": person.id, "c": channel, "v": value},
            )


def _eviction(s: Session, prop, today: date) -> None:
    """One invented household with a nonpayment matter in court, so the status shows."""
    from upp.agreement.legal import open_matter, record_step

    owing = s.execute(
        text(
            "SELECT a.id FROM agreement.agreement a JOIN ledger.journal_line j "
            "ON j.agreement_id = a.id AND j.account_type = 'RECEIVABLE' "
            "WHERE a.property_id = :p AND a.status IN ('active', 'draft') GROUP BY a.id "
            "ORDER BY sum(j.signed_amount) DESC, a.id LIMIT 1"
        ),
        {"p": prop},
    ).scalar()
    if owing is None:
        return
    open_matter(s, owing, reason="nonpayment", served_on=today - timedelta(days=24), today=today)
    record_step(
        s,
        owing,
        stage="complaint_filed",
        on_date=today - timedelta(days=14),
        case_number="DEMO-26-0001-LT",
        court="Demonstration District Court",
        today=today,
    )
    record_step(s, owing, stage="hearing_set", on_date=today + timedelta(days=6), today=today)


def _promises(s: Session, prop, today: date) -> None:
    """Invented promises to pay on three households that owe: two open, one broken."""
    owing = s.execute(
        text(
            "SELECT a.id, sum(j.signed_amount) AS owed FROM agreement.agreement a "
            "JOIN ledger.journal_line j ON j.agreement_id = a.id "
            "AND j.account_type = 'RECEIVABLE' WHERE a.property_id = :p "
            "AND a.status IN ('active', 'draft') GROUP BY a.id HAVING sum(j.signed_amount) > 0 "
            "ORDER BY sum(j.signed_amount) DESC, a.id OFFSET 1 LIMIT 3"
        ),
        {"p": prop},
    ).all()
    plan = [  # made days ago, promised days ahead (negative is past), share, channel, words
        (2, 5, 1, "phone", "I get paid on Friday and will bring it to the office."),
        (1, 9, Decimal("0.5"), "in_person", "Half now with my next check, the rest after."),
        (10, -3, 1, "text", None),
    ]
    for (a, owed), (ago, ahead, share, channel, words) in zip(owing, plan, strict=False):
        s.execute(
            text(
                "INSERT INTO agreement.promise_to_pay (agreement_id, amount, made_on, "
                "promised_on, channel, their_words) VALUES (:a, :amt, :m, :o, :c, :w)"
            ),
            {
                "a": a,
                "amt": (Decimal(owed) * Decimal(share)).quantize(Decimal("0.01")),
                "m": today - timedelta(days=ago),
                "o": today + timedelta(days=ahead),
                "c": channel,
                "w": words,
            },
        )


def _equipment(s: Session, prop, today: date) -> None:
    """An invented equipment register (decision 0028): the clubhouse laundry, the clubhouse
    and pool plant, and appliances in some homes. Makes, models and serials are invented."""
    rows = []
    for n in range(1, 5):
        for kind, make, model in (
            ("washer", "Brightwash", "BW-40"),
            ("dryer", "Brightwash", "BD-40"),
        ):
            rows.append(
                dict(
                    space=None,
                    place="Clubhouse laundry",
                    kind=kind,
                    owned="community",
                    make=make,
                    model=model,
                    serial=f"DEMO-{kind[:2].upper()}-{n:03d}",
                    label=f"{kind.capitalize()} {n}",
                    installed=date(2023, 4, 1),
                    warranty=date(2027, 4, 1) if n < 4 else today + timedelta(days=40),
                )
            )
    rows.append(
        dict(
            space=None,
            place="Clubhouse",
            kind="air_conditioner",
            owned="community",
            make="Coolridge",
            model="CR-5T",
            serial="DEMO-AC-CLUB",
            label="Rooftop unit",
            installed=date(2016, 6, 1),
            warranty=date(2021, 6, 1),
        )
    )
    rows.append(
        dict(
            space=None,
            place="Pool",
            kind="pool_equipment",
            owned="community",
            make="Northline",
            model="NP-2",
            serial="DEMO-POOL-1",
            label="Pool pump",
            installed=date(2022, 5, 1),
            warranty=date(2025, 5, 1),
        )
    )
    sites = (
        s.execute(
            text(
                "SELECT sp.id FROM inventory.space sp JOIN inventory.home_placement hp "
                "ON hp.lot_id = sp.id AND hp.valid @> current_date WHERE sp.property_id = :p "
                "ORDER BY sp.code"
            ),
            {"p": prop},
        )
        .scalars()
        .all()
    )
    for n, site in enumerate(sites[::6]):
        rows.append(
            dict(
                space=site,
                place=None,
                kind="air_conditioner",
                owned="resident",
                make="Coolridge",
                model="CR-2T",
                serial=f"DEMO-AC-{n:04d}",
                label=None,
                installed=date(2012 + n % 12, 5, 1),
                warranty=date(2022 + n % 12, 5, 1),
            )
        )
        rows.append(
            dict(
                space=site,
                place=None,
                kind="water_heater",
                owned="resident",
                make="Heatwell",
                model="HW-40",
                serial=f"DEMO-WH-{n:04d}",
                label=None,
                installed=date(2015 + n % 10, 9, 1),
                warranty=date(2021 + n % 10, 9, 1),
            )
        )
        if n % 3 == 0:
            for kind in ("washer", "dryer"):
                rows.append(
                    dict(
                        space=site,
                        place=None,
                        kind=kind,
                        owned="resident",
                        make="Brightwash",
                        model="BH-1",
                        serial=None,
                        label=None,
                        installed=None,
                        warranty=None,
                    )
                )
    for r in rows:
        s.execute(
            text(
                "INSERT INTO inventory.equipment (property_id, space_id, place, kind, owned_by, "
                "make, model, serial_number, label, installed_on, warranty_until) VALUES (:p, "
                ":space, :place, CAST(:kind AS inventory.equipment_kind), :owned, :make, :model, "
                ":serial, :label, :installed, :warranty)"
            ),
            {"p": prop, **r},
        )


def _streets(s: Session, prop) -> None:
    """Place the home sites on streets, in site-number order, about twenty to a street."""
    lots = (
        s.execute(
            text(
                "SELECT id FROM inventory.space WHERE property_id = :p AND space_type = 'lot' "
                "ORDER BY code"
            ),
            {"p": prop},
        )
        .scalars()
        .all()
    )
    per = -(-len(lots) // len(STREETS))
    for n, name in enumerate(STREETS):
        run = lots[n * per : (n + 1) * per]
        if not run:
            break
        street = s.execute(
            text(
                "INSERT INTO inventory.space (property_id, space_type, code, name) "
                "VALUES (:p, 'section', :c, :n) RETURNING id"
            ),
            {"p": prop, "c": f"ST{n + 1:02d}", "n": name},
        ).scalar_one()
        s.execute(
            text("UPDATE inventory.space SET parent_id = :st WHERE id = ANY(:ids)"),
            {"st": street, "ids": run},
        )


def build(plain: Engine, ledger: Engine, seed: int = 7) -> dict:
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        synthetic_pull(folder, rng)
        pull = load_pull(folder, AS_OF)
    conv = convert(plain, ledger, pull, shortcode=SHORTCODE)
    prop = conv.property_id

    # Names for the synthetic residents, in place of the conversion's pseudonyms.
    names = [(g, f) for g in GIVEN for f in FAMILY]
    rng.shuffle(names)
    with Session(plain) as s:
        s.execute(
            text("UPDATE entity.entity SET display_name = 'Kingsbrook Estates' WHERE id = :p"),
            {"p": prop},
        )
        s.execute(
            text(
                "UPDATE inventory.property_profile SET address_line1 = '1 Kingsbrook Drive', "
                "locality = 'Demonstration', postal_code = '00000', opened_year = 1972, "
                "acreage = 41.5, age_qualified = false, office_phone = '(555) 010-0100', "
                "description = 'A synthetic community for demonstration: tree-lined streets "
                "around a central green, a clubhouse and pool, and residents who have stayed "
                "for decades.', amenities = ARRAY['Clubhouse', 'Pool', 'Playground', "
                "'Storm shelter', 'Walking trail'], water = 'submetered', sewer = "
                "'community_billed', electric = 'resident_direct', gas = 'resident_direct', "
                "trash = 'community_billed' WHERE entity_id = :p"
            ),
            {"p": prop},
        )
        # An invented owning entity, so ownership can be shown.
        owner = create_entity(
            s,
            shortcode="KBH",
            legal_name="Kingsbrook Demonstration Holdings LLC",
            kind=EntityKind.SPE,
        ).id
        record_ownership(
            s, parent_id=owner, child_id=prop, percentage="100", start=date(2020, 1, 1)
        )
        parties = s.execute(
            text(
                "SELECT DISTINCT ap.party_id FROM agreement.agreement_party ap "
                "JOIN agreement.agreement a ON a.id = ap.agreement_id "
                "WHERE a.property_id = :p ORDER BY 1"
            ),
            {"p": prop},
        ).scalars()
        for party, (given, family) in zip(parties, names, strict=False):
            s.execute(
                text("UPDATE identity.party SET given_name = :g, family_name = :f WHERE id = :p"),
                {"g": given, "f": family, "p": party},
            )
        # Synthetic homes on most home sites, so the home site screen can be shown whole.
        # Invented makers, serials and labels; none is a real home.
        makers = ["Northfield Homes", "Lakeshore Built", "Cedar Ridge", "Harbor Point"]
        sites = s.execute(
            text(
                "SELECT s.id, lower(oc.during)::date AS since, ap.party_id FROM inventory.space s "
                "LEFT JOIN inventory.occupancy_claim oc ON oc.space_id = s.id "
                "LEFT JOIN agreement.agreement_party ap ON ap.agreement_id = oc.agreement_id "
                "AND ap.role = 'lessee' WHERE s.property_id = :p ORDER BY s.code"
            ),
            {"p": prop},
        ).all()
        for n, site in enumerate(sites):
            if n % 9 == 8:
                continue
            home = s.execute(
                text(
                    "INSERT INTO inventory.home (serial_number, hud_labels, manufacturer, "
                    "model_year, title_state, title_number, owner_party_id, "
                    "registered_entity_id) VALUES (:sn, :hud, :m, :y, 'MI', :t, :o, :p) "
                    "RETURNING id"
                ),
                {
                    "sn": f"DEMO{n:05d}AB",
                    "hud": [f"DEM{n:06d}"],
                    "m": makers[n % len(makers)],
                    "y": 1988 + (n * 7) % 36,
                    "t": f"T-DEMO-{n:05d}",
                    "o": site.party_id,
                    "p": prop,
                },
            ).scalar_one()
            s.execute(
                text(
                    "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
                    "VALUES (:h, :l, daterange(:d, NULL))"
                ),
                {"h": home, "l": site.id, "d": site.since or date(2020, 1, 1)},
            )
        _streets(s, prop)
        # The team member who runs the console.
        jordan = create_person(s, "Jordan", "Reyes", registered_at=prop)
        grant_role(s, jordan, "team_member", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
        _account(s, jordan, "jordan@kingsbrook.example", "team_member", prop)
        assign_role(s, jordan, "property_manager", prop, datetime(2026, 1, 1, tzinfo=UTC))
        # The controller who approves and issues vendor payments (decision 0050).
        morgan = create_person(s, "Morgan", "Lee", registered_at=prop)
        grant_role(s, morgan, "team_member", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
        _account(s, morgan, CONTROLLER, "team_member", prop)
        assign_role(s, morgan, "controller", prop, datetime(2026, 1, 1, tzinfo=UTC))
        # The Principal, who holds every right: entities, properties and custom fields.
        taylor = create_person(s, "Taylor", "Brooks", registered_at=prop)
        grant_role(s, taylor, "team_member", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
        _account(s, taylor, PRINCIPAL, "team_member", prop)
        assign_role(s, taylor, "principal", prop, datetime(2026, 1, 1, tzinfo=UTC))
        # Residents with sign-ins: the first few current leases by home site.
        homes = s.execute(
            text(
                "SELECT a.id, ap.party_id, p.given_name, p.family_name, sp.code "
                "FROM agreement.agreement a JOIN agreement.agreement_party ap "
                "ON ap.agreement_id = a.id AND ap.role = 'lessee' "
                "JOIN identity.party p ON p.id = ap.party_id "
                "JOIN agreement.agreement_space x ON x.agreement_id = a.id "
                "JOIN inventory.space sp ON sp.id = x.space_id "
                "WHERE a.property_id = :p ORDER BY sp.code"
            ),
            {"p": prop},
        ).all()
        logins = []
        for h in homes[:8]:
            login = f"{h.given_name}.{h.family_name}@kingsbrook.example".lower().replace("'", "")
            _account(s, h.party_id, login, "resident", prop)
            assign_role(s, h.party_id, "resident", prop, datetime(2026, 1, 1, tzinfo=UTC))
            logins.append((login, h))
        s.commit()

    # The operating bank account, so payments have somewhere to land.
    with unit_of_work(ledger) as ls:
        books = use_books(ls, prop)
        operating = (
            ls.connection()
            .execute(
                text(
                    "INSERT INTO ledger.bank_account (entity_id, ledger_account_id, name, "
                    "institution, account_last4, is_trust, purpose, opened_on) VALUES (:e, :l, "
                    "'Operating', 'Demonstration Bank', '0000', false, 'operating', "
                    "'2026-01-01') RETURNING id"
                ),
                {"e": prop, "l": books["Operating bank"].id},
            )
            .scalar_one()
        )
        # Onboarded as a sponsored merchant so residents can pay by card (decision 0034).
        # Synthetic details only.
        ls.connection().execute(
            text(
                "INSERT INTO payments.merchant (property_id, legal_name, doing_business_as, "
                "tax_id_last4, settlement_account_id, annual_card_volume, largest_payment, "
                "accepts_cards) VALUES (:p, 'Demonstration Community LLC', :dba, '0000', :b, "
                "480000, 5000, true)"
            ),
            {"p": prop, "dba": "Kingsbrook Estates", "b": operating},
        )
        ls.connection().execute(
            text(
                "INSERT INTO payments.merchant_owner (property_id, name, title, ownership_pct, "
                "controls) VALUES (:p, 'Demonstration Owner', 'Managing member', 100, true)"
            ),
            {"p": prop},
        )

    def signed_in(login: str) -> str:
        with transaction(plain, "upp_auth") as s:
            return sign_in(s, login, PASSWORD).session_token

    team_token = signed_in("jordan@kingsbrook.example")
    # Three residents have signed already. The first lease stays a draft and the second is
    # sent and waiting, so the whole flow can be shown from the start.
    for login, h in logins[2:5]:
        with transaction(plain, "upp_app", team_token) as s:
            send_lease(s, h.id, actor="demo")
        with transaction(plain, "upp_app", signed_in(login)) as s:
            packet = signing_packet(s, h.id)
            sign_lease(
                s,
                h.id,
                typed_name=f"{h.given_name} {h.family_name}",
                shown_sha256=packet["sha256"].hex(),
                agreed_to_electronic_records=True,
                device={"ip": "198.51.100.1", "user_agent": "demonstration seed"},
            )
    with transaction(plain, "upp_app", team_token) as s:
        send_lease(s, logins[1][1].id, actor="demo")  # sent, waiting for the resident

    # Service requests, in residents' words.
    now = datetime.now(UTC)
    asks = [
        (
            homes[10],
            "routine_maintenance",
            "The outdoor spigot by the driveway won't shut off "
            "all the way. It's been dripping since yesterday.",
            timedelta(hours=5),
        ),
        (
            homes[25],
            "resident_inquiry",
            "Could someone tell me when the pool opens for the "
            "season? My grandchildren are visiting in May.",
            timedelta(hours=1),
        ),
        (
            homes[40],
            "noise_neighbor",
            "There has been a dog barking late at night two doors "
            "down. I didn't want to knock on their door myself.",
            timedelta(minutes=30),
        ),
        (
            logins[0][1],
            "routine_maintenance",
            "The streetlight in front of my home flickers after dark.",
            timedelta(minutes=20),
        ),
    ]
    with Session(plain) as s:
        reported = []
        for h, category, words, ago in asks:
            reported.append(
                report_issue(
                    s,
                    property_id=prop,
                    category=category,
                    channel="phone" if category != "routine_maintenance" else "portal",
                    summary=words.split(".")[0][:80],
                    their_words=words,
                    party_id=h.party_id,
                    agreement_id=h.id,
                    reported_at=now - ago,
                    actor="demo",
                )
            )
        # The two maintenance requests are Jordan's, so field mode opens to a day's work
        # (decision 0021); the others wait to be assigned.
        for issue, (_, category, _, _) in zip(reported, asks, strict=True):
            if category == "routine_maintenance":
                assign(s, issue.id, jordan)
        _request_details(s, reported, asks)
        # A household moving in next week, with its punch list planned (D02 §06).
        plan_punch_list(
            s, logins[1][1].id, move_in_on=(now + timedelta(days=4)).date(), items_total=22
        )
        _contacts(s, prop)
        _eviction(s, prop, now.date())
        _promises(s, prop, now.date())
        _equipment(s, prop, now.date())
        _vendors(s, prop, now)
        _calls(s, prop, now)
        _email(s, prop, jordan)
        _maintenance(s, prop, now.date())
        _site_plan(s, prop)
        _comps(s, prop, now.date())
        _benchmarks(s, now.date())
        _reviews(s, prop, now.date(), logins)
        _surveys(s, prop, now, logins)
        _polls(s, prop, now, logins)
        _floor_plans(s, prop)
        digest_demo.seed(s, prop, now)
        frontdesk_demo.seed(s, prop, [h.id for _, h in logins[2:5]] + [homes[12].id], now)
        _home_details(s, prop, now.date())
        s.commit()
    _parts(plain, ledger, prop)
    _amenities(plain, ledger, prop, homes, logins)
    _payables(plain, ledger, prop, jordan, morgan, now)
    _vendor_contacts(plain, prop, jordan, now)
    _notifications(plain, prop, logins, team_token)
    return {"property": prop, "logins": logins}


def _notifications(plain: Engine, prop, logins, team_token: str) -> None:
    """A few notifications already in the bell (decision 0079): what the day's events would
    have written, so every door opens with something to read. Nothing is sent outside."""
    from upp.notify import events
    from upp.notify import service as notify

    def seed(s):
        issue = s.execute(
            text(
                "SELECT id FROM service.service_issue WHERE property_id = :p AND status "
                "IN ('open', 'responded') ORDER BY reported_at DESC LIMIT 1"
            ),
            {"p": prop},
        ).scalar()
        if issue:
            events.service_received(s, None, issue)
        signed = logins[2][1].id
        events.lease_signed(s, None, signed)
        bill = s.execute(
            text(
                "SELECT id FROM payables.bill WHERE property_id = :p AND status = 'received' "
                "ORDER BY received_at DESC LIMIT 1"
            ),
            {"p": prop},
        ).scalar()
        if bill:
            events.invoice_received(s, None, bill)
        for _, h in logins[2:5]:
            notify.emit(
                s,
                None,
                kind="community.digest",
                recipients=notify.lessees(s, h.id),
                property_id=prop,
                href="/digest",
                in_app_only=True,
                property="Kingsbrook Estates",
                body="The Digest for tomorrow is ready to read.",
            )

    events.system(plain, seed, token=team_token)


# Invented polls (decision 0045): one open to every household, sent by text, answering now;
# one closed, yes or no, to one street; one open to the team.
def _polls(s: Session, prop, now: datetime, logins) -> None:
    from upp.comms.broadcast import streets
    from upp.comms.providers import Sender

    rng = random.Random(40)
    conn = s.connection()
    today = now.date()
    keep_open = {h.party_id for _, h in logins}

    def answer(sent, poll_id, share, picks, weights):
        q = polls.question_of(conn, poll_id)
        for party, _token in sent.tokens.items():
            if party in keep_open or rng.random() > share:
                continue
            iid = s.execute(
                text("SELECT id FROM survey.invitation WHERE survey_id = :s AND party_id = :p"),
                {"s": poll_id, "p": party},
            ).scalar_one()
            via = rng.choices(["text", "link", "portal"], [55, 35, 10])[0]
            s.execute(
                text("SELECT survey.record(:i, CAST(:a AS jsonb), :v)"),
                {
                    "i": iid,
                    "a": json.dumps({str(q["id"]): rng.choices(picks, weights)[0]}),
                    "v": via,
                },
            )

    first_street = (streets(s, prop) or [None])[0]
    if first_street:
        pid = polls.save_draft(
            conn,
            prop,
            question="Should the pool stay open until 10 PM on summer weekends?",
            ask="confirm",
            choices=None,
        )
        sent = polls.send_poll(
            s,
            Sender(),
            poll_id=pid,
            property_id=prop,
            community="Kingsbrook Estates",
            audience_key=f"street:{first_street['id']}",
            channel="email",
            closes_on=today + timedelta(days=3),
            show_results=True,
            today=today,
            base_url="https://kingsbrook.example",
        )
        answer(sent, pid, 0.7, ["yes", "no"], [68, 32])
        polls.close(conn, pid)

    pid = polls.save_draft(
        conn,
        prop,
        question="Which Saturday suits you best for the summer cookout?",
        ask="choice",
        choices=["June 13", "June 20", "June 27"],
    )
    sent = polls.send_poll(
        s,
        Sender(),
        poll_id=pid,
        property_id=prop,
        community="Kingsbrook Estates",
        audience_key="all",
        channel="sms",
        closes_on=today + timedelta(days=6),
        show_results=True,
        today=today,
        base_url="https://kingsbrook.example",
    )
    answer(sent, pid, 0.45, ["June 13", "June 20", "June 27"], [22, 51, 27])

    pid = polls.save_draft(
        conn,
        prop,
        question="Which day works best for the monthly team lunch?",
        ask="choice",
        choices=["Tuesday", "Wednesday", "Thursday"],
        audience_kind="team",
    )
    polls.send_poll(
        s,
        Sender(),
        poll_id=pid,
        property_id=prop,
        community="Kingsbrook Estates",
        audience_key="team",
        channel="portal",
        closes_on=today + timedelta(days=4),
        show_results=True,
        today=today,
        base_url="https://kingsbrook.example",
    )
    polls.save_draft(
        conn,
        prop,
        question="Which amenity should we improve next?",
        ask="choice",
        choices=["Clubhouse kitchen", "Playground", "Walking path lighting", "Dog park"],
    )


# Invented amenities (decision 0042). Fees, deposits and windows are demonstration values;
# each property sets its own.
CLUBHOUSE_WAIVER = (
    "I am responsible for the clubhouse and everyone I invite while it is booked to me. I "
    "will leave it as I found it, keep to the house rules and the hours booked, and pay for "
    "any damage or extra cleaning, which may be taken from the deposit. No glass by the "
    "pool, no smoking indoors, and music down by 10 PM."
)
SUITE_WAIVER = (
    "The guest suite is for the visiting family and friends of residents. I will be "
    "responsible for my guests and the suite during their stay, check-in is from 3 PM and "
    "check-out by 11 AM, and damage or extra cleaning may be taken from the deposit."
)
AMENITIES = [
    # code, name, kind, access, unit, fee, deposit, units, capacity, min, max, location,
    # description, rules, hours (weekday range, opens, closes), waiver
    (
        "CLUB",
        "Clubhouse",
        "clubhouse",
        "reserve",
        "hour",
        "25",
        "150",
        1,
        80,
        2,
        8,
        "Central green",
        "The great room with a kitchen, seating for 80 and a covered porch facing the green.",
        "Bookings include setup and cleanup time. Decorations without "
        "tape on the walls. Music down by 10 PM.",
        ((1, 7), "08:00", "22:00"),
        ("Clubhouse Use Agreement", CLUBHOUSE_WAIVER),
    ),
    (
        "POOL",
        "Pool",
        "pool",
        "open",
        None,
        "0",
        "0",
        0,
        40,
        1,
        None,
        "Beside the clubhouse",
        "Heated pool with a shallow end and shaded seating.",
        "No lifeguard on duty. Swimmers who cannot swim stay with a swimmer who can. "
        "No glass in the pool area.",
        ((1, 7), "09:00", "21:00"),
        None,
    ),
    (
        "FIT",
        "Fitness Room",
        "fitness",
        "open",
        None,
        "0",
        "0",
        0,
        12,
        1,
        None,
        "Clubhouse, lower level",
        "Treadmills, bikes, free weights and a stretching area.",
        "Wipe down equipment after use. Residents 16 and over.",
        ((1, 7), "05:00", "23:00"),
        None,
    ),
    (
        "SUITE",
        "Guest Suite",
        "guest_suite",
        "reserve",
        "night",
        "75",
        "100",
        1,
        4,
        1,
        7,
        "Clubhouse, east wing",
        "A furnished one-bedroom suite for visiting family and "
        "friends, with a kitchenette and a private entrance.",
        "Up to four guests. Seven nights at most. No pets; assistance animals are always welcome.",
        None,
        ("Guest Suite Agreement", SUITE_WAIVER),
    ),
    (
        "STOR",
        "Storage Units",
        "storage",
        "rent",
        "month",
        "45",
        "0",
        12,
        None,
        1,
        None,
        "North lot",
        "Ten by ten storage units with roll-up doors and lights.",
        "No flammable liquids. Your own lock.",
        None,
        None,
    ),
    (
        "RVB",
        "RV and Boat Lot",
        "rv_boat",
        "rent",
        "month",
        "60",
        "0",
        8,
        None,
        1,
        None,
        "Behind the maintenance shop",
        "Gated, gravel spaces for RVs, boats and trailers up to 40 feet.",
        "Registered vehicles only. No living in vehicles.",
        None,
        None,
    ),
    (
        "PLAY",
        "Playground",
        "playground",
        "open",
        None,
        "0",
        "0",
        0,
        None,
        1,
        None,
        "Central green",
        "Play structure and swings for ages 2 to 12.",
        "Play at your own risk. The equipment is designed for ages 2 to 12.",
        ((1, 7), "08:00", "20:00"),
        None,
    ),
    (
        "LAUNDRY",
        "Laundry Room",
        "laundry",
        "open",
        None,
        "0",
        "0",
        0,
        6,
        1,
        None,
        "Clubhouse, lower level",
        "Four washers and four dryers.",
        None,
        ((1, 7), "06:00", "22:00"),
        None,
    ),
]


# Invented parts (decision 0046): sku, name, category, unit, fits, vendor, bin, min, reorder,
# max, counted, cost per unit. Costs and counts are invented for demonstration.
PARTS = [
    (
        "FLT-16251",
        "Furnace filter 16x25x1",
        "filters",
        "each",
        "furnace",
        "Demo Heating & Cooling",
        "A-1",
        4,
        6,
        24,
        18,
        "6.40",
    ),
    (
        "FLT-20201",
        "Return filter 20x20x1",
        "filters",
        "each",
        "air_conditioner",
        "Demo Heating & Cooling",
        "A-2",
        2,
        4,
        12,
        3,
        "7.15",
    ),
    (
        "IGN-HSI-41",
        "Hot surface igniter",
        "hvac",
        "each",
        "furnace",
        "Demo Heating & Cooling",
        "B-1",
        1,
        1,
        3,
        2,
        "38.00",
    ),
    (
        "PLB-WAX-3",
        "Wax ring with flange",
        "plumbing",
        "each",
        None,
        "Demo Plumbing Co.",
        "C-4",
        2,
        3,
        10,
        7,
        "4.85",
    ),
    (
        "PLB-FLP-2",
        "Toilet flapper, 2 inch",
        "plumbing",
        "each",
        None,
        "Demo Plumbing Co.",
        "C-5",
        3,
        4,
        12,
        2,
        "6.25",
    ),
    (
        "ELC-GFCI-20",
        "GFCI receptacle, 20 amp",
        "electrical",
        "each",
        None,
        "Demo Electric LLC",
        "D-2",
        2,
        3,
        8,
        5,
        "21.50",
    ),
    (
        "DRY-VENT-4",
        "Dryer vent hose, 4 inch, 8 feet",
        "appliance",
        "each",
        "dryer",
        "Demo Appliance Service",
        "E-1",
        1,
        2,
        6,
        0,
        "14.90",
    ),
    (
        "PMP-PSW-4060",
        "Pressure switch 40/60",
        "plumbing",
        "each",
        "well_pump",
        "Demo Plumbing Co.",
        "F-1",
        1,
        1,
        2,
        1,
        "32.75",
    ),
    (
        "GEN-OF-57",
        "Generator oil filter",
        "other",
        "each",
        "generator",
        "Demo Electric LLC",
        "F-3",
        1,
        2,
        4,
        3,
        "11.20",
    ),
]


def _amenities(plain: Engine, ledger: Engine, prop, homes, logins) -> None:
    from zoneinfo import ZoneInfo

    from upp.amenity import service as am

    with Session(plain) as s:
        conn = s.connection()
        made = {}
        for (
            code,
            name,
            kind,
            access,
            unit,
            fee,
            deposit,
            n,
            cap,
            mn,
            mx,
            where,
            about,
            rules,
            hours,
            waiver,
        ) in AMENITIES:
            form = {
                "code": code,
                "name": name,
                "kind": kind,
                "access": access,
                "unit": unit,
                "fee": fee,
                "deposit": deposit,
                "unit_count": str(n or 1),
                "capacity": str(cap) if cap else "",
                "min_units": str(mn),
                "max_units": str(mx) if mx else "",
                "location": where,
                "description": about,
                "rules": rules,
                "waiver_required": "yes" if waiver else "",
                "waiver_title": waiver[0] if waiver else "",
                "waiver_text": waiver[1] if waiver else "",
            }
            made[code] = am.create(conn, prop, form)
            if hours:
                (d0, d1), opens, closes = hours
                am.set_hours(
                    conn,
                    made[code],
                    prop,
                    {
                        **{f"opens_{d}": opens for d in range(d0, d1 + 1)},
                        **{f"closes_{d}": closes for d in range(d0, d1 + 1)},
                    },
                )
        tz = ZoneInfo(
            s.execute(
                text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"),
                {"p": prop},
            ).scalar_one()
        )
        s.commit()
    now = datetime.now(UTC)
    today = now.astimezone(tz).date()
    active = [h for h in homes if h.id not in {x.id for _, x in logins}]
    first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)  # since last month
    # A few bookings and rentals, so the register, calendar and timeline can be shown.
    plan = [
        (
            "CLUB",
            logins[5][1],
            today + timedelta(days=3),
            "14:00",
            "18:00",
            None,
            40,
            "Birthday party",
        ),
        (
            "CLUB",
            active[12],
            today + timedelta(days=10),
            "10:00",
            "13:00",
            None,
            25,
            "Book club brunch",
        ),
        (
            "SUITE",
            logins[6][1],
            today + timedelta(days=6),
            None,
            None,
            today + timedelta(days=9),
            2,
            "Daughter visiting",
        ),
        ("STOR", active[20], first, None, None, None, None, None),
        ("STOR", active[33], first, None, None, None, None, None),
        ("STOR", active[5], first, None, None, None, None, None),
        ("RVB", active[41], first, None, None, None, None, None),
    ]
    for code, h, day, start, end, last, guests, purpose in plan:
        try:
            am.book(
                ledger,
                amenity_id=made[code],
                agreement_id=h.id,
                party_id=h.party_id,
                day=max(day, today) if code != "STOR" and code != "RVB" else day,
                start=start,
                end=end,
                last_day=last,
                guests=guests,
                purpose=purpose,
                channel="team",
                waiver_accepted=True,
                actor="demo",
                now=datetime.combine(day, datetime.min.time().replace(hour=9), tz)
                if day < today
                else now,
            )
        except am.AmenityRefused:
            continue  # a demonstration household whose lease is not in force


def _parts(plain: Engine, ledger: Engine, prop) -> None:
    """A shop and a truck, a parts catalog with bins and levels, opening counts posted to
    the books, filters used on the fall furnace service and a vent hose out of stock."""
    from decimal import Decimal

    from upp.supply import stock

    with Session(plain) as s:
        s.execute(text("SELECT set_config('upp.actor', '', true)"))
        shop = stock.add_stockroom(s, property_id=prop, name="Maintenance Shop")
        truck = stock.add_stockroom(s, property_id=prop, name="Truck 1", kind="truck")
        vendors = dict(
            s.execute(
                text(
                    "SELECT p.organization_name, v.id FROM service.vendor v JOIN identity.party p "
                    "ON p.id = v.party_id WHERE v.home_property_id = :p"
                ),
                {"p": prop},
            ).all()
        )
        lines = []
        for sku, name, cat, unit, fits, vendor, label, mn, rp, mx, count, cost in PARTS:
            part = stock.add_part(
                s,
                property_id=prop,
                sku=sku,
                name=name,
                category=cat,
                unit=unit,
                fits_kind=fits,
                preferred_vendor_id=vendors.get(vendor),
            )
            stock.set_bin(
                s,
                stockroom_id=shop,
                part_id=part,
                label=label,
                min_qty=Decimal(mn),
                reorder_point=Decimal(rp),
                max_qty=Decimal(mx),
            )
            lines.append((part, sku, count, Decimal(cost)))
        fall = s.execute(
            text(
                "SELECT o.issue_id FROM service.pm_occurrence o JOIN inventory.equipment q "
                "ON q.id = o.equipment_id WHERE q.property_id = :p AND q.kind = 'furnace' "
                "AND o.completed_at IS NOT NULL LIMIT 1"
            ),
            {"p": prop},
        ).scalar()
        s.commit()
    by_sku = {}
    for part, sku, count, cost in lines:
        by_sku[sku] = part
        if count:
            stock.opening(
                ledger,
                stockroom_id=shop,
                part_id=part,
                quantity=Decimal(count),
                unit_cost=cost,
                actor="",
            )
    if fall:
        stock.issue(
            ledger,
            stockroom_id=shop,
            part_id=by_sku["FLT-16251"],
            quantity=Decimal(2),
            issue_id=fall,
            actor="",
        )
    stock.transfer(
        ledger,
        from_stockroom=shop,
        to_stockroom=truck,
        part_id=by_sku["FLT-16251"],
        quantity=Decimal(4),
        actor="",
    )
    _orders(plain, ledger, prop, shop, by_sku, vendors)


def _orders(plain: Engine, ledger: Engine, prop, shop, by_sku: dict, vendors: dict) -> None:
    """Invented purchase orders (decision 0049): filters bought, received and invoiced; a
    plumbing order waiting for the General Manager; a pressure tank waiting for the
    Principal. Prices are invented for demonstration."""
    from datetime import date
    from decimal import Decimal

    from upp.supply import orders

    with Session(plain) as s:
        s.execute(text("SELECT set_config('upp.actor', '', true)"))
        casey = s.execute(
            text(
                "SELECT id FROM identity.party WHERE given_name = 'Casey' AND family_name = "
                "'Lund' AND registered_entity_id = :p"
            ),
            {"p": prop},
        ).scalar()

        def make(vendor, lines, emergency=False, note=None):
            o = orders.create(
                s,
                property_id=prop,
                vendor_id=vendors[vendor],
                requested_by=casey,
                emergency=emergency,
                note=note,
            )
            for sku, desc, qty, cost in lines:
                if sku:
                    orders.add_line(
                        s,
                        o,
                        part_id=by_sku[sku],
                        stockroom_id=shop,
                        quantity=Decimal(qty),
                        unit_cost=Decimal(cost),
                    )
                else:
                    orders.add_line(
                        s, o, description=desc, quantity=Decimal(qty), unit_cost=Decimal(cost)
                    )
            orders.submit(s, o)
            return o

        filters = make("Demo Heating & Cooling", [("FLT-16251", None, 12, "6.40")])
        orders.place(s, filters)
        make(
            "Demo Plumbing Co.",
            [
                ("PLB-FLP-2", None, 10, "6.25"),
                (None, "Shut-off valve rebuild kit, 1 inch", 1, "320.00"),
            ],
        )
        make(
            "Demo Plumbing Co.",
            [(None, "Well 2 pressure tank, 86 gallon", 1, "1450.00")],
            note="Tank is waterlogged; pre-charge will not hold",
        )
        s.commit()
    with Session(plain) as s:
        line = orders.lines(s, filters)[0]
    orders.receive(
        ledger,
        filters,
        {line["id"]: Decimal(12)},
        packing_slip="HC-20418",
        by_party=casey,
        actor="",
    )
    orders.record_invoice(
        ledger,
        filters,
        invoice_number="HC-INV-7731",
        invoice_date=date.today(),
        amount=Decimal("76.80"),
        actor="",
    )


# Invented reviews and site ratings (decision 0036). Reviewer names are initials only.
SITE_RATINGS = [
    # platform, days ago, rating, review count
    ("google", 120, 4.0, 121),
    ("google", 9, 4.2, 138),
    ("facebook", 30, 4.4, 41),
    ("yelp", 200, 3.6, 9),
]
ONLINE_REVIEWS = [
    # site, days ago, stars, name as shown, words, reply
    (
        "google",
        4,
        2,
        "M. R.",
        "Took three calls to get the water shutoff looked at. The office "
        "staff were kind about it but it should not take that long.",
        None,
    ),
    (
        "google",
        16,
        5,
        "D. K.",
        "Clean streets, friendly neighbors and the manager knows "
        "everyone by name. We have lived here six years.",
        "Thank you. Six years with us means a great deal to the whole team.",
    ),
    (
        "facebook",
        27,
        4,
        "L. P.",
        "Nice community and the new playground is great. Wish the laundry room had one more dryer.",
        None,
    ),
]
RESIDENT_REVIEWS = [
    # resident index, days ago, stars, title, words, reply
    (2, 6, 5, "Repairs done fast", "The faucet was fixed the same afternoon I asked.", None),
    (3, 22, 3, "Speeding on the back street", "Cars cut through too fast near the park.",
     "Thank you for telling us. Speed bumps go in on the back street next month."),
    (4, 40, 4, "Good place to live", None, None),
]  # fmt: skip


# Invented survey answers (decision 0039): two quarterly rounds, a few service follow-ups
# and move-ins, each answer drawn from these words. Nothing here was said by a real person.
SURVEY_WORDS = {
    "good": [
        "Jordan remembered my grandson's name from the summer picnic.",
        "The streets are kept beautifully and the office always calls back.",
        "Quiet, safe and the neighbors look out for each other.",
        "The new mailbox stand was a nice touch.",
        "Repairs are done right the first time.",
    ],
    "mixed": [
        "More events for families with young children would be welcome.",
        "The laundry room could use another dryer.",
        "Mostly good. The pool opened later than we expected.",
    ],
    "low": [
        "Took three calls to get the water shutoff looked at.",
        "Cars speed on the back street near the park and nothing has changed.",
        "My service request was closed but the leak is still there.",
    ],
}


def _surveys(s: Session, prop, now: datetime, logins) -> None:
    import hashlib
    import json
    import secrets

    rng = random.Random(38)
    conn = s.connection()
    surveys.adopt_standard(conn, prop, "Kingsbrook Estates")
    live = {
        k: i
        for k, i in s.execute(
            text("SELECT kind, id FROM survey.survey WHERE property_id = :p AND status = 'live'"),
            {"p": prop},
        ).all()
    }
    people = (
        s.execute(text(surveys.LESSEES + " ORDER BY a.reference, ap.id"), {"p": prop})
        .mappings()
        .all()
    )
    signed_in = {h.party_id for _, h in logins}
    people = [p for p in people if p["party_id"] not in signed_in]

    def qids(kind):
        return s.execute(
            text(
                "SELECT id, kind, choices FROM survey.question WHERE survey_id = :s "
                "ORDER BY position"
            ),
            {"s": live[kind]},
        ).all()

    def invite(kind, reason, key, person, at, answer=True, mood=None, answered=None):
        iid = s.execute(
            text(
                "INSERT INTO survey.invitation (survey_id, property_id, agreement_id, party_id, "
                "reason, subject_key, token_hash, channel, delivery, delivery_reason, "
                "expires_on, created_at) VALUES (:s, :p, :a, :party, :r, :k, :h, 'email', "
                "'logged', 'Invented for the demonstration', :exp, :at) RETURNING id"
            ),
            {
                "s": live[kind],
                "p": prop,
                "a": person["agreement_id"],
                "party": person["party_id"],
                "r": reason,
                "k": key,
                "h": hashlib.sha256(secrets.token_bytes(24)).digest(),
                "exp": (at + timedelta(days=14)).date(),
                "at": at,
            },
        ).scalar_one()
        if not answer:
            return None
        mood = mood or rng.choices(["good", "mixed", "low"], [70, 22, 8])[0]
        answers = {}
        for qid, qkind, choices in qids(kind):
            if qkind == "nps":
                v = {
                    "good": rng.choice([9, 9, 10, 10, 8]),
                    "mixed": rng.choice([7, 8, 6]),
                    "low": rng.choice([2, 4, 5]),
                }[mood]
            elif qkind == "csat":
                v = {
                    "good": rng.choice([5, 5, 4]),
                    "mixed": rng.choice([3, 4]),
                    "low": rng.choice([1, 2]),
                }[mood]
            elif qkind == "confirm":
                v = "no" if mood == "low" and rng.random() < 0.7 else "yes"
            elif qkind == "choice":
                v = rng.choice(choices) if rng.random() < 0.8 else None
            else:
                v = rng.choice(SURVEY_WORDS[mood]) if rng.random() < 0.45 else None
            if v is not None:
                answers[str(qid)] = str(v)
        return s.execute(
            text("SELECT survey.record(:i, CAST(:a AS jsonb), 'link', :at)"),
            {
                "i": iid,
                "a": json.dumps(answers),
                "at": answered or min(at + timedelta(hours=rng.randint(2, 70)), now),
            },
        ).scalar_one()

    # Two quarterly rounds, each to most households; about three in five answer.
    rounds = [("2026-Q3", now - timedelta(days=118)), ("2026-Q4", now - timedelta(days=24))]
    for key, sent in rounds:
        for n, person in enumerate(people[:90]):
            invite(
                "pulse",
                "pulse",
                key,
                person,
                sent + timedelta(minutes=n),
                answer=rng.random() < 0.6,
            )
    # Service follow-ups and move-ins over the last two months.
    for n, person in enumerate(people[90:104]):
        invite(
            "service",
            "service",
            f"demo-{n}",
            person,
            now - timedelta(days=rng.randint(3, 60)),
            mood="low" if n in (2, 9) else rng.choice(["good", "good", "good", "mixed"]),
        )
    for person in people[104:110]:
        invite(
            "move_in",
            "move_in",
            str(person["agreement_id"]),
            person,
            now - timedelta(days=rng.randint(10, 80)),
        )
    # Two recent answers whose follow-ups wait on the team: one below the standard, owed
    # within 24 hours, and one delighted household to invite to review in person.
    if len(people) > 111:
        invite(
            "service",
            "service",
            "demo-recent-low",
            people[110],
            now - timedelta(hours=40),
            mood="low",
            answered=now - timedelta(hours=27),
        )
        invite("pulse", "pulse", "2026-Q4", people[111], now - timedelta(days=4), mood="good")
    # Follow-ups older than a week were closed by the team; newer ones wait.
    for f in s.execute(
        text("SELECT id, kind FROM survey.follow_up WHERE property_id = :p AND created_at < :cut"),
        {"p": prop, "cut": now - timedelta(days=7)},
    ).all():
        outcome, note = (
            ("resolved", "Called the same day; the GM confirmed it was put right.")
            if f.kind == "recovery"
            else ("invited", "Asked in person at the mailbox; glad to.")
        )
        s.execute(
            text(
                "UPDATE survey.follow_up SET closed_at = created_at + interval '20 hours', "
                "closed_by = 'demo', outcome = :o, note = :n WHERE id = :f"
            ),
            {"o": outcome, "n": note, "f": f.id},
        )
    # A quarterly survey waiting in one resident's portal.
    if len(logins) > 3:
        h = logins[3][1]
        invite(
            "pulse",
            "pulse",
            "2026-Q4",
            {"agreement_id": h.id, "party_id": h.party_id},
            now - timedelta(days=2),
            answer=False,
        )


# Invented floor plans for the two unit types (decision 0037): bedrooms, bathrooms, and each
# room's name, kind, length and width in feet.
FLOOR_PLANS = {
    "UT-1": (2, 1, "Single-section home, 14 by 70 feet", [
        ("Living room", "living", 15.5, 13.5), ("Kitchen", "kitchen", 13.5, 11),
        ("Primary bedroom", "bedroom", 13.5, 12), ("Bedroom 2", "bedroom", 10.5, 9.5),
        ("Bathroom", "bathroom", 8, 5.5), ("Laundry", "laundry", 6, 5)]),
    "UT-2": (3, 2, "Multi-section home, 28 by 60 feet", [
        ("Living room", "living", 17, 15), ("Kitchen", "kitchen", 14, 12.5),
        ("Dining room", "dining", 12, 11), ("Primary bedroom", "bedroom", 15, 13),
        ("Bedroom 2", "bedroom", 11.5, 10), ("Bedroom 3", "bedroom", 11, 10),
        ("Primary bath", "bathroom", 10, 7.5), ("Hall bath", "bathroom", 8, 5.5),
        ("Laundry", "laundry", 7, 6)]),
}  # fmt: skip


def _floor_plans(s: Session, prop) -> None:
    for code, (beds, baths, words, plan) in FLOOR_PLANS.items():
        cat = s.execute(
            text(
                "UPDATE inventory.space_category SET bedrooms = :b, bathrooms = :ba, "
                "description = :d WHERE property_id = :p AND code = :c RETURNING id"
            ),
            {"b": beds, "ba": baths, "d": words, "p": prop, "c": code},
        ).scalar()
        if cat is None:
            continue
        for i, (name, kind, length, width) in enumerate(plan, start=1):
            s.execute(
                text(
                    "INSERT INTO inventory.category_room (category_id, property_id, name, kind, "
                    "length_ft, width_ft, position) VALUES (:c, :p, :n, :k, :l, :w, :i)"
                ),
                {"c": cat, "p": prop, "n": name, "k": kind, "l": length, "w": width, "i": i},
            )


# Invented home details, color labels and custom fields (decision 0038), in the shapes the
# Rent Manager conversion writes. No real home, color or field value.
DEMO_SIDING = ["White", "Tan", "Country Beige", "Clay", "Flint", "Gray"]
DEMO_SHUTTERS = ["Black", "Green", "White", None]
DEMO_CABINETS = ["Rustic Chestnut", "Cinnamon Maple", "White", None]
DEMO_LABELS = [("Make Ready", "#DF82F0"), ("Rental Home", "#D630B5"), ("Collections", "#C0504D")]
DEMO_FIELDS = [
    ("space", "hud_309_inspection_status", "HUD 309 Inspection Status", "choice",
     "HUD Installation", ["Passed", "Failed", "Scheduled"]),
    ("space", "electrical_permit", "Electrical Permit", "text",
     "Electrical Permit and Inspection", None),
    ("space", "shed", "Shed", "yes_no", "Site Features", None),
    ("home", "apr", "APR", "number", "Home Loan", None),
    ("home", "set_company", "Set Company", "text", "Delivery and Set", None),
    ("home", "central_ac_installed", "Central AC Installed", "yes_no",
     "Construction and Features", None),
]  # fmt: skip


def _home_details(s: Session, prop, today: date) -> None:
    homes = s.execute(
        text(
            "SELECT h.id, hp.lot_id, c.name, c.code, c.bedrooms, c.bathrooms, "
            "row_number() OVER (ORDER BY sp.code) AS n FROM inventory.home h "
            "JOIN inventory.home_placement hp ON hp.home_id = h.id "
            "JOIN inventory.space sp ON sp.id = hp.lot_id "
            "JOIN inventory.space_category c ON c.id = sp.category_id WHERE sp.property_id = :p"
        ),
        {"p": prop},
    ).all()
    labels = [
        s.execute(
            text(
                "INSERT INTO governance.label (entity_id, name, hex) VALUES (:e, :n, :h) "
                "RETURNING id"
            ),
            {"e": prop, "n": name, "h": hexv},
        ).scalar_one()
        for name, hexv in DEMO_LABELS
    ]
    defs = {}
    for i, (rtype, key, label, dtype, section, choices) in enumerate(DEMO_FIELDS):
        defs[key] = s.execute(
            text(
                "INSERT INTO governance.field_definition (entity_id, record_type, key, label, "
                "data_type, choices, section, position) VALUES (:e, :r, :k, :l, :t, :c, :s, :i) "
                "RETURNING id"
            ),
            {
                "e": prop,
                "r": rtype,
                "k": key,
                "l": label,
                "t": dtype,
                "c": choices,
                "s": section,
                "i": i,
            },
        ).scalar_one()

    def put(key, record, column, value):
        s.execute(
            text(
                f"INSERT INTO governance.field_value (definition_id, record_id, property_id, "
                f"{column}) VALUES (:d, :r, :p, :v)"
            ),
            {"d": defs[key], "r": record, "p": prop, "v": value},
        )

    for h in homes:
        n = h.n
        wide = h.code == "UT-2"
        s.execute(
            text(
                "UPDATE inventory.home SET model_name = :m, width_ft = :w, length_ft = :l, "
                "square_feet = :sq, bedrooms = :b, bathrooms = :ba, asset_tag = :t WHERE id = :h"
            ),
            {
                "m": h.name,
                "w": 28 if wide else 14,
                "l": 60 if wide else 70,
                "sq": 1680 if wide else 980,
                "b": h.bedrooms,
                "ba": h.bathrooms,
                "t": f"A-{n:04d}",
                "h": h.id,
            },
        )
        finishes = [
            ("siding", DEMO_SIDING[n % len(DEMO_SIDING)], "Vinyl", None, None),
            ("shutters", DEMO_SHUTTERS[n % len(DEMO_SHUTTERS)], None, None, 8),
            ("roof", "Charcoal", "Shingled", "30#", None),
            ("cabinets", DEMO_CABINETS[n % len(DEMO_CABINETS)], None, None, None),
            ("countertops", "Ivory Cashmere" if n % 3 == 0 else None, None, None, None),
            ("interior_walls", "Casper Cashmere", "Drywall", None, None),
            ("vinyl_flooring", "Alabaster" if n % 2 else "Heartwood", None, None, None),
        ]
        for surface, color, material, rating, qty in finishes:
            if surface == "shutters" and color is None:
                continue
            if not any((color, material, rating)):
                continue
            s.execute(
                text(
                    "INSERT INTO inventory.home_finish (home_id, surface, color, material, "
                    "rating, quantity) VALUES (:h, :s, :c, :m, :r, :q)"
                ),
                {"h": h.id, "s": surface, "c": color, "m": material, "r": rating, "q": qty},
            )
        if n % 3 != 2:
            for i, (name, kind, length, width) in enumerate(FLOOR_PLANS[h.code][3], start=1):
                if kind in ("bathroom", "laundry"):
                    continue
                s.execute(
                    text(
                        "INSERT INTO inventory.home_room (home_id, name, kind, length_ft, "
                        "width_ft, position) VALUES (:h, :n, :k, :l, :w, :i)"
                    ),
                    {
                        "h": h.id,
                        "n": name.title(),
                        "k": kind,
                        "l": length + (n % 2) * 0.5,
                        "w": width,
                        "i": i,
                    },
                )
        s.execute(
            text(
                "INSERT INTO inventory.home_status (home_id, track, status, during) VALUES "
                "(:h, 'condition', :c, daterange(:d, NULL)), "
                "(:h, 'title', :t, daterange(:d, NULL))"
            ),
            {
                "h": h.id,
                "c": "Ready" if n % 7 else "Make Ready",
                "t": "Clear Title" if n % 4 else "Title with Lien",
                "d": today - timedelta(days=30 + n * 11),
            },
        )
        if n % 5 == 0:
            put("apr", h.id, "value_number", Decimal("8.75") + (n % 4))
        put("set_company", h.id, "value_text", "Demo Home Movers")
        put("central_ac_installed", h.id, "value_bool", n % 3 != 0)
        put("hud_309_inspection_status", h.lot_id, "value_text", "Passed")
        put("shed", h.lot_id, "value_bool", n % 6 == 0)
        if n % 4 == 0:
            put("electrical_permit", h.lot_id, "value_text", f"EP-DEMO-{n:04d}")
        s.execute(
            text("UPDATE inventory.space SET lot_length_ft = :l, lot_width_ft = :w WHERE id = :s"),
            {"l": 100 + (n % 3) * 3, "w": 45 if n % 2 else 50, "s": h.lot_id},
        )
        if n % 7 == 0:
            s.execute(
                text(
                    "INSERT INTO governance.label_assignment (label_id, record_type, record_id, "
                    "property_id) VALUES (:l, 'space', :r, :p)"
                ),
                {"l": labels[0], "r": h.lot_id, "p": prop},
            )
    owing = s.execute(
        text(
            "SELECT j.agreement_id FROM ledger.journal_line j JOIN agreement.agreement a "
            "ON a.id = j.agreement_id WHERE a.property_id = :p AND j.account_type = 'RECEIVABLE' "
            "GROUP BY j.agreement_id HAVING sum(j.signed_amount) > 500 ORDER BY j.agreement_id "
            "LIMIT 6"
        ),
        {"p": prop},
    ).scalars()
    for agreement in owing:
        s.execute(
            text(
                "INSERT INTO governance.label_assignment (label_id, record_type, record_id, "
                "property_id) VALUES (:l, 'agreement', :r, :p)"
            ),
            {"l": labels[2], "r": agreement, "p": prop},
        )


def _reviews(s: Session, prop, today: date, logins) -> None:
    for platform, ago, rating, count in SITE_RATINGS:
        reputation.record_rating(
            s.connection(),
            prop,
            platform=platform,
            rating=rating,
            review_count=count,
            observed_on=today - timedelta(days=ago),
            today=today,
            source_note="Invented for the demonstration",
        )
    for site, ago, stars, name, words, answer in ONLINE_REVIEWS:
        rid = reputation.add_online_review(
            s.connection(),
            prop,
            source=site,
            rating=stars,
            reviewed_on=today - timedelta(days=ago),
            today=today,
            reviewer=name,
            body=words,
        )
        if answer:
            reputation.reply(s.connection(), prop, rid, answer)
    for i, ago, stars, title, words, answer in RESIDENT_REVIEWS:
        if i >= len(logins):
            continue
        h = logins[i][1]
        rid = s.execute(
            text(
                "INSERT INTO reputation.review (property_id, source, rating, title, body, "
                "party_id, agreement_id, reviewed_on) VALUES (:p, 'resident', :r, :t, :b, "
                ":me, :a, :d) RETURNING id"
            ),
            {
                "p": prop,
                "r": stars,
                "t": title,
                "b": words,
                "me": h.party_id,
                "a": h.id,
                "d": today - timedelta(days=ago),
            },  # fmt: skip
        ).scalar_one()
        if answer:
            reputation.reply(s.connection(), prop, rid, answer)


# Invented comparable communities (decision 0035): name, operator, city, miles, sites, built,
# then readings as (days ago, rent, occupancy %, source). The last comp's only reading is
# stale, so the screen shows how an old reading is kept and left out.
COMPS = {
    "KBX": [
        ("Demo Maple Ridge", "Demo Communities LLC", "Demo Township", 2.4, 212, 1978,
         [(150, 585.0, 93.0, "call"), (21, 598.0, 94.5, "call")]),
        ("Demo Lakeview Estates", None, "Demo Township", 4.1, 168, 1985,
         [(35, 640.0, 97.0, "website")]),
        ("Demo Sunset Meadows", "Demo Housing Group", "Demo City", 6.8, 254, 1972,
         [(12, 575.0, 88.0, "visit")]),
        ("Demo Briarwood", None, "Demo City", 7.5, 120, 1990,
         [(48, 655.0, None, "listing"), (48, None, 96.0, "call")]),
        ("Demo Oak Hollow", "Demo Communities LLC", "Demo Village", 9.2, 96, 1968,
         [(140, 540.0, 85.0, "report")]),
    ],
    "CHX": [
        ("Demo Pine Crest", None, "Demo Falls", 3.0, 150, 1981, [(18, 610.0, 95.0, "call")]),
        ("Demo Riverbend", None, "Demo Falls", 5.6, 205, 1976, [(26, 585.0, 92.0, "website")]),
        ("Demo Cedar Glen", None, "Demo Junction", 8.1, 132, 1988, [(40, 625.0, 97.0, "visit")]),
    ],
    "WBX": [
        ("Demo Prairie View", None, "Demo Crossing", 4.4, 110, 1979, [(30, 525.0, 89.0, "call")]),
        ("Demo Elm Park", None, "Demo Crossing", 6.0, 90, 1983, [(55, 505.0, 86.0, "website")]),
    ],
}  # fmt: skip


def _comps(s: Session, prop, today: date) -> None:
    code = s.execute(text("SELECT shortcode FROM entity.entity WHERE id = :p"), {"p": prop})
    for name, operator, city, miles, sites, built, readings in COMPS.get(code.scalar(), []):
        comp = market.add_comp(
            s.connection(),
            prop,
            name=name,
            operator=operator,
            locality=city,
            distance_mi=Decimal(str(miles)),
            units=sites,
            year_built=built,
        )
        for ago, rent, occupancy, source in readings:
            market.record(
                s.connection(),
                prop,
                comp,
                observed_on=today - timedelta(days=ago),
                rent=Decimal(str(rent)) if rent is not None else None,
                occupancy=Decimal(str(occupancy)) if occupancy is not None else None,
                source=source,
                source_note="Invented for the demonstration",
                today=today,
            )


# Benchmark figures for the demonstration (decision 0048). The manufactured housing figures
# are invented and marked Synthetic on every screen; the one multifamily figure is IREM's
# published 2024 national median, read from its summary on 2026-12-08, and is Confirmed.
BENCHMARKS = [
    # source, metric, class, region, statistic, value, confidence, citation
    ("manual_report", "occupancy", "manufactured_housing", "MI", "median", "93.0", "synthetic",
     "Invented for the demonstration"),
    ("manual_report", "occupancy", "manufactured_housing", "MI", "top_quartile", "97.5",
     "synthetic", "Invented for the demonstration"),
    ("manual_report", "occupancy", "manufactured_housing", "US", "median", "92.0", "synthetic",
     "Invented for the demonstration"),
    ("manual_report", "avg_rent", "manufactured_housing", "MI", "median", "650", "synthetic",
     "Invented for the demonstration"),
    ("manual_report", "noi_margin", "manufactured_housing", "US", "median", "58.0", "synthetic",
     "Invented for the demonstration"),
    ("manual_report", "opex_per_unit", "manufactured_housing", "US", "median", "2650",
     "synthetic", "Invented for the demonstration"),
    ("manual_report", "delinquency", "manufactured_housing", "US", "median", "9.0",
     "synthetic", "Invented for the demonstration"),
    ("manual_report", "response_hours", "manufactured_housing", "US", "median", "20",
     "synthetic", "Invented for the demonstration"),
    ("manual_report", "review_rating", "manufactured_housing", "US", "median", "4.4",
     "synthetic", "Invented for the demonstration"),
    ("irem_ieiq_2024", "opex_per_unit", "multifamily", "US", "median", "7981.42", "confirmed",
     "IREM Income/Expense IQ National Summary 2024, total operating expenses per unit"),
]  # fmt: skip


def _benchmarks(s: Session, today: date) -> None:
    for source, metric, cls, region, stat, value, conf, citation in BENCHMARKS:
        synthetic = conf == "synthetic"
        bench.record(
            s.connection(),
            bench.Reading(
                source=source,
                metric=metric,
                asset_class=cls,
                region=region,
                size_band="any",
                statistic=stat,
                value=Decimal(value),
                period_start=date(2025, 1, 1) if synthetic else date(2024, 1, 1),
                period_end=date(2025, 12, 31) if synthetic else date(2024, 12, 31),
                published_on=date(2026, 6, 1) if synthetic else date(2025, 9, 1),
                confidence=conf,
                citation=citation,
            ),
            today=today,
        )


VENDORS = [
    # name, trade, insurance days from today (None = none on file), W-9 on file
    ("Demo Plumbing Co.", "plumbing", 210, True),
    ("Demo Electric LLC", "electrical", 18, True),
    ("Demo Heating & Cooling", "hvac", 340, True),
    ("Demo Appliance Service", "appliance", -12, True),
    ("Demo Lawn & Snow", "snow_removal", 95, False),
    ("Demo Home Movers", "home_setup", None, False),
]


# A one-pixel white PNG, the photo on the demonstration's completed preventive work.
SAMPLE_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c494441"
    "54789c63f8ffff3f0005fe02fe0def46b80000000049454e44ae426082"
)


def _maintenance(s: Session, prop, today: date) -> None:
    """Invented preventive maintenance (decision 0043): community plant with lifecycle
    figures, plans from the library and one property template, one season's work done, one
    overdue and one opened inside its lead window. Costs and readings are invented."""
    from decimal import Decimal

    from upp.service import pm

    # The plans are held by the community's maintenance technician. Opening due work is the
    # schedule's act, not a person's, so it stays out of the activity feed.
    tech = create_person(s, "Casey", "Lund", registered_at=prop)
    grant_role(s, tech, "team_member", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
    s.execute(text("SELECT set_config('upp.actor', '', true)"))

    def piece(kind, place, label, make, installed, cost=None, meter=None, shutoff=None):
        return s.execute(
            text(
                "INSERT INTO inventory.equipment (property_id, place, kind, owned_by, make, label, "
                "installed_on, replacement_cost, meter_unit, shut_off_location) VALUES (:p, :pl, "
                "CAST(:k AS inventory.equipment_kind), 'community', :mk, :l, :i, :c, :m, :so) "
                "RETURNING id"
            ),
            {
                "p": prop,
                "pl": place,
                "k": kind,
                "mk": make,
                "l": label,
                "i": installed,
                "c": cost,
                "m": meter,
                "so": shutoff,
            },
        ).scalar_one()

    def library(name, kind):
        return s.execute(
            text(
                "SELECT id FROM service.pm_template WHERE property_id IS NULL AND name = :n "
                "AND kind = :k"
            ),
            {"n": name, "k": kind},
        ).scalar_one()

    furnace = piece(
        "furnace",
        "Clubhouse",
        "Clubhouse furnace",
        "Warmline",
        date(2011, 10, 1),
        Decimal("5400"),
        shutoff="Gas valve behind the furnace closet door",
    )
    generator = piece(
        "generator",
        "Well house",
        "Standby generator",
        "Steadypower",
        date(2016, 11, 1),
        Decimal("14500"),
        "hours",
        "Main breaker on the transfer switch, well house east wall",
    )
    pump = piece(
        "well_pump",
        "Well 2",
        "Well 2 pump",
        "Deepflow",
        date(2014, 5, 1),
        Decimal("6200"),
        "hours",
        "Disconnect on the well 2 pressure tank",
    )
    s.execute(
        text(
            "UPDATE inventory.equipment SET replacement_cost = 9800, shut_off_location = "
            "'Rooftop disconnect beside the unit' WHERE property_id = :p AND label = 'Rooftop unit'"
        ),
        {"p": prop},
    )
    rooftop = s.execute(
        text(
            "SELECT id FROM inventory.equipment WHERE property_id = :p AND label = 'Rooftop unit'"
        ),
        {"p": prop},
    ).scalar_one()
    for reading, ago in ((Decimal("1200"), 60), (Decimal("1520"), 5)):
        pm.record_reading(
            s,
            pump,
            reading,
            at=datetime.combine(today - timedelta(days=ago), datetime.min.time(), UTC),
        )
    pm.record_reading(s, generator, Decimal("388"))
    vents = pm.create_template(
        s,
        property_id=prop,
        name="Dryer Vent and Lint Check",
        kind="dryer",
        trigger="time",
        every="1 month",
        lead_days=7,
        est_minutes=15,
        source="Kingsbrook supplement S-04, laundry (demonstration)",
        steps=[
            pm.Step("Clean the lint screen and housing"),
            pm.Step("Check the vent run and the outside hood for lint"),
            pm.Step("Run a cycle and feel for airflow at the hood", needs_photo=False),
        ],
    )
    pump_service = pm.create_template(
        s,
        property_id=prop,
        name="Pump Service",
        kind="well_pump",
        trigger="meter",
        every_meter=Decimal("500"),
        est_minutes=45,
        source="Deepflow owner's manual, service intervals (demonstration)",
        steps=[
            pm.Step("Check the pressure switch cut-in and cut-out", needs_reading="psi"),
            pm.Step("Check the tank pre-charge", needs_reading="psi"),
        ],
    )
    plans = [
        (library("Heating Pre-Season Service", "furnace"), furnace, None, date(2026, 8, 1)),
        (library("Emergency Generator Test", "generator"), generator, None, date(2026, 11, 1)),
        (library("Cooling Transition", "air_conditioner"), rooftop, None, today),
        (vents, None, "dryer", today + timedelta(days=3)),
        (pump_service, pump, None, today - timedelta(days=90)),
    ]
    for template, equipment, kind, starts in plans:
        pm.add_plan(
            s,
            property_id=prop,
            template_id=template,
            equipment_id=equipment,
            kind=kind,
            starts_on=starts,
            assignee=tech,
            assignee_kind="team_member",
        )
    made = pm.generate(s, [prop], today)
    # The fall heating service was done: mark its checklist and complete it.
    fall = s.execute(
        text(
            "SELECT id, issue_id FROM service.pm_occurrence WHERE id = ANY(:m) "
            "AND equipment_id = :e"
        ),
        {"m": made, "e": furnace},
    ).one()
    photo = s.execute(
        text(
            "INSERT INTO service.issue_photo (issue_id, stage, media_type, content, by_party) "
            "VALUES (:i, 'after', 'image/png', :c, :b) RETURNING id"
        ),
        {"i": fall.issue_id, "c": SAMPLE_PNG, "b": tech},
    ).scalar_one()
    s.execute(
        text(
            "INSERT INTO service.issue_event (issue_id, kind, by_party) VALUES (:i, 'arrived', :b)"
        ),
        {"i": fall.issue_id, "b": tech},
    )
    for step in pm.checklist(s, fall.id):
        reading = Decimal("118") if step["needs_reading"] else None
        if step["position"] == 3:
            pm.mark(
                s,
                fall.id,
                3,
                "attention",
                by_party=tech,
                note="Ignitor slow on the second try; watch it this winter",
            )
        else:
            pm.mark(
                s,
                fall.id,
                step["position"],
                "ok",
                by_party=tech,
                reading=reading,
                photo_id=photo if step["needs_photo"] else None,
            )
    pm.complete(s, fall.id, by_party=tech, minutes=70, words="Serviced for the season.")
    s.execute(text("SELECT set_config('upp.actor', 'demo', true)"))


CONTROLLER = "morgan@kingsbrook.example"
PRINCIPAL = "principal@kingsbrook.example"
# People who act for vendors in the vendor portal (decision 0066). Invented.
VENDOR_LOGINS = (
    ("Demo Heating & Cooling", "Sam", "Ortiz", "sam@heatcool.example"),
    ("Demo Electric LLC", "Riley", "Chen", "riley@demoelectric.example"),
)


def _vendor_contacts(plain: Engine, prop, jordan, now: datetime) -> None:
    with Session(plain) as s:
        for vendor, given, family, login in VENDOR_LOGINS:
            vid = s.execute(
                text(
                    "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = "
                    "v.party_id WHERE p.organization_name = :n"
                ),
                {"n": vendor},
            ).scalar_one()
            person = create_person(s, given, family, registered_at=prop)
            grant_role(s, person, "vendor_contact", prop, start=now - timedelta(days=30))
            _account(s, person, login, "vendor_contact", prop)
            s.execute(
                text(
                    "INSERT INTO service.vendor_contact (vendor_id, party_id, added_by_party, "
                    "added_at) VALUES (:v, :p, :b, :t)"
                ),
                {"v": vid, "p": person, "b": jordan, "t": now - timedelta(days=30)},
            )
        s.commit()


def _payables(plain: Engine, ledger: Engine, prop, jordan, morgan, now: datetime) -> None:
    """Invented invoices at each of the seven stages (decision 0050), simulated ACH settings,
    and verified bank accounts for two vendors. Routing numbers are published test values
    with valid check digits; account numbers are invented. No money moves."""
    from upp.payables import service as ap

    today = now.date()
    with plain.connect() as c:
        funding = c.execute(
            text(
                "SELECT id FROM ledger.bank_account WHERE entity_id = :p AND purpose = 'operating'"
            ),
            {"p": prop},
        ).scalar_one()
        vendors = dict(
            c.execute(
                text(
                    "SELECT p.organization_name, v.id FROM service.vendor v JOIN identity.party p "
                    "ON p.id = v.party_id WHERE v.home_property_id = :p"
                ),
                {"p": prop},
            ).all()
        )
    ap.set_origination(
        ledger,
        property_id=prop,
        rail="ach",
        funding_account_id=funding,
        odfi_routing="011000015",
        odfi_name="Demonstration Bank",
        company_id="9000000001",
        company_name="KINGSBROOK EST",
    )
    # Treasury timing (decision 0067), invented figures: the operating cash earns 4% and one
    # vendor offers 2/10 net 30, worth about 37% a year, so that discount is taken.
    ap.set_treasury(ledger, prop, cash_yield_pct=Decimal("4.000"), card_reward_pct=Decimal("1.500"))
    ap.set_terms(
        ledger,
        vendors["Demo Lawn & Snow"],
        net_days=30,
        network_enrolled=False,
        discount_pct=Decimal("2.000"),
        discount_days=10,
    )
    earlier = now - timedelta(days=10)
    for name, account in (
        ("Demo Plumbing Co.", "4100022233"),
        ("Demo Heating & Cooling", "77004411"),
    ):
        bank = ap.add_bank(
            ledger,
            vendor_id=vendors[name],
            property_id=prop,
            routing="021000021",
            account=account,
            account_type="checking",
            holder_name=name,
            source="vendor_form",
            by_party=jordan,
        )
        ap.verify_bank(ledger, bank, by_party=morgan, note="Confirmed with the owner", now=earlier)
        with ledger.begin() as c:  # the signed form arrived the day before the call
            c.execute(
                text("UPDATE payables.vendor_bank SET added_at = :t WHERE id = :b"),
                {"t": earlier - timedelta(days=1), "b": bank},
            )

    def received(vendor, number, amount, days_ago, memo):
        d = today - timedelta(days=days_ago)
        return ap.receive_invoice(
            ledger,
            property_id=prop,
            vendor_id=vendors[vendor],
            number=number,
            bill_date=d,
            received_on=d,
            amount=Decimal(amount),
            memo=memo,
            by_party=jordan,
        )

    def approved(*args, principal=False):
        b = received(*args)
        ap.approve_invoice(ledger, b, by_party=morgan, is_principal=principal, today=today)
        return b

    def entered(*args, account="Repairs and maintenance", principal=False):
        b = approved(*args, principal=principal)
        amount = Decimal(args[2])
        ap.enter_invoice(ledger, b, lines=[ap.Line(account, amount, args[4])], by_party=morgan)
        return b

    # A payment already made and cleared, and one waiting for approval.
    # Each is paid on its last fee-free bank day (decision 0067): due three days ago.
    entered("Demo Plumbing Co.", "DP-2211", "385.00", 33, "Main line repair, site 14")
    entered(
        "Demo Heating & Cooling",
        "HC-0918",
        "1240.00",
        33,
        "Clubhouse furnace service",
        account="Contract services",
        principal=True,
    )
    paid_run = ap.request_payment(
        ledger,
        property_id=prop,
        pay_on=today - timedelta(days=3),
        by_party=jordan,
        now=now - timedelta(days=5),
    )
    ap.approve_payment(ledger, paid_run, by_party=morgan, now=now - timedelta(days=4))
    ap.issue_payment(ledger, paid_run, by_party=morgan, now=now - timedelta(days=3))
    ap.mark_paid(ledger, paid_run, on=today - timedelta(days=2))
    entered("Demo Plumbing Co.", "DP-2240", "212.50", 18, "Water heater valve, site 31")
    entered(
        "Demo Heating & Cooling",
        "HC-0944",
        "460.00",
        18,
        "Pool heater inspection",
        account="Contract services",
    )
    ap.request_payment(
        ledger, property_id=prop, pay_on=today + timedelta(days=12), by_party=jordan, now=now
    )
    # Invoices at the earlier stages, and one the vendor has been told is delayed.
    entered(
        "Demo Electric LLC",
        "DE-5102",
        "640.00",
        6,
        "Street light heads, Aspen Way",
        account="Common area expense",
        principal=True,
    )
    approved("Demo Appliance Service", "AS-778", "175.00", 4, "Dryer repair, model home")
    received("Demo Electric LLC", "DE-5119", "98.00", 1, "Clubhouse outlet")
    received("Demo Lawn & Snow", "LS-1203", "1850.00", 2, "December plowing contract")
    held = received("Demo Plumbing Co.", "DP-2252", "720.00", 3, "Sewer camera, Birch Lane")
    # The invoices above are dated in the past; each was received and acknowledged that day.
    with ledger.begin() as c:
        c.execute(
            text(
                "UPDATE payables.bill SET received_at = received_on + interval '10 hours', "
                "acknowledged_at = received_on + interval '10 hours' WHERE property_id = :p"
            ),
            {"p": prop},
        )
        # The paid invoices moved through their stages on the days they happened.
        c.execute(
            text(
                "UPDATE payables.bill b SET approved_at = b.received_at + interval '1 day', "
                "entered_at = b.received_at + interval '1 day 2 hours', "
                "paid_at = r.paid_on + interval '16 hours' "
                "FROM payables.payment_bill pb JOIN payables.payment pm ON pm.id = pb.payment_id "
                "JOIN payables.run r ON r.id = pm.run_id "
                "WHERE pb.bill_id = b.id AND r.id = :r"
            ),
            {"r": paid_run},
        )
        c.execute(
            text(
                "UPDATE payables.run SET requested_at = :n - interval '5 days', "
                "approved_at = :n - interval '4 days', issued_at = :n - interval '3 days' "
                "WHERE id = :r"
            ),
            {"r": paid_run, "n": now},
        )
    ap.hold_bill(
        ledger,
        held,
        why="The camera report it covers has not reached us yet, and we pay when the work is "
        "documented.",
        until=today + timedelta(days=21),
        by_party=morgan,
        today=today,
    )


def _vendors(s: Session, prop, now) -> None:
    """An invented vendor register (decision 0028). Names, numbers and emails are invented:
    phones in the 555-01xx range, emails at vendor.example."""
    today = now.date()
    first = None
    for n, (name, trade, days, w9) in enumerate(VENDORS):
        party = s.execute(
            text(
                "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
                "VALUES ('organization', :n, :p) RETURNING id"
            ),
            {"n": name, "p": prop},
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO service.vendor (party_id, home_property_id, trade, phone, email, "
                "license_number, insurance_until, w9_on_file) VALUES (:party, :p, "
                "CAST(:t AS service.vendor_trade), :ph, :em, :lic, :ins, :w9) RETURNING id"
            ),
            {
                "party": party,
                "p": prop,
                "t": trade,
                "ph": f"(555) 555-01{60 + n:02d}",
                "em": f"office{n + 1}@vendor.example",
                "lic": f"DEMO-LIC-{n + 1:04d}",
                "ins": None if days is None else today + timedelta(days=days),
                "w9": w9,
            },
        ).scalar_one()
        if first is None:
            first = party
    # One request already sent to the plumber, with access bounded to the work (D24 §09).
    issue = s.execute(
        text(
            "SELECT id FROM service.service_issue WHERE property_id = :p "
            "AND status IN ('open', 'responded') ORDER BY reported_at LIMIT 1"
        ),
        {"p": prop},
    ).scalar()
    if issue is not None and first is not None:
        s.execute(
            text(
                "INSERT INTO service.work_order (issue_id, assignee, assignee_kind, scheduled, "
                "resident_summary, vendor_access) VALUES (:i, :a, 'vendor', "
                "tstzrange(:f, :t), 'A plumber will come to look at it', tstzrange(:f, :t))"
            ),
            {
                "i": issue,
                "a": first,
                "f": now + timedelta(days=1),
                "t": now + timedelta(days=1, hours=3),
            },
        )


def _site_plan(s: Session, prop) -> None:
    """An invented site plan (decision 0029): six streets off a spine road, every home site
    placed on it in site-number order. Stands in for the recorded plat until one is filed."""
    from upp.web.siteplan import demo_plan, demo_positions, image_facts, sha256

    sites = (
        s.execute(
            text(
                "SELECT id FROM inventory.space WHERE property_id = :p AND space_type = 'lot' "
                "AND retired_at IS NULL ORDER BY code"
            ),
            {"p": prop},
        )
        .scalars()
        .all()
    )
    data = demo_plan(len(sites))
    media, w, h = image_facts(data)
    plan = s.execute(
        text(
            "INSERT INTO inventory.site_plan (property_id, title, media_type, content, width, "
            "height, sha256) VALUES (:p, 'Demonstration site plan', :m, :c, :w, :h, :s) "
            "RETURNING id"
        ),
        {"p": prop, "m": media, "c": data, "w": w, "h": h, "s": sha256(data)},
    ).scalar_one()
    for space, (x, y) in zip(sites, demo_positions(len(sites)), strict=False):
        s.execute(
            text(
                "INSERT INTO inventory.space_position (plan_id, space_id, x, y) "
                "VALUES (:pl, :sp, :x, :y)"
            ),
            {"pl": plan, "sp": space, "x": x, "y": y},
        )


# Two more invented communities, so the portfolio level can be shown (decision 0016). Each
# is stood up through the same conversion path as Kingsbrook.
COMPANIONS = [
    # shortcode, name, sites, occupied, base rent, region
    ("CHX", "Cedar Hollow", 186, 179, 598.0, "MI"),
    ("WBX", "Willow Bend", 148, 123, 512.0, "IN"),
]
ASSET_MANAGER = "avery@portfolio.example"


def build_companions(plain: Engine, ledger: Engine, seed: int = 11) -> list:
    """The other assets of the demonstration portfolio, and an asset manager who sees all
    three. Residents keep the conversion's pseudonyms; nobody signs in as one."""
    rng = random.Random(seed)
    made = []
    for code, name, sites, occupied, rent, region in COMPANIONS:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            synthetic_pull(folder, rng, sites=sites, occupied=occupied, name=name, base_rent=rent)
            pull = load_pull(folder, AS_OF)
        conv = convert(plain, ledger, pull, shortcode=code)
        with Session(plain) as s:
            s.execute(
                text("UPDATE entity.entity SET display_name = :n WHERE id = :p"),
                {"n": name, "p": conv.property_id},
            )
            s.execute(
                text("UPDATE inventory.property_profile SET region = :r WHERE entity_id = :p"),
                {"r": region, "p": conv.property_id},
            )
            _comps(s, conv.property_id, date.today())
            s.commit()
        made.append(conv.property_id)
    with Session(plain) as s:
        everyone = s.execute(
            text(
                "SELECT entity_id FROM inventory.property_profile pp JOIN entity.entity e "
                "ON e.id = pp.entity_id WHERE e.shortcode IN ('KBX', 'CHX', 'WBX')"
            )
        ).scalars()
        avery = create_person(s, "Avery", "Morgan", registered_at=made[0])
        for prop in everyone:
            grant_role(s, avery, "team_member", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
            assign_role(s, avery, "asset_manager", prop, datetime(2026, 1, 1, tzinfo=UTC))
        _account(s, avery, ASSET_MANAGER, "team_member", made[0])
        s.commit()
    return made


def _demo_photo(w: int = 240, h: int = 180) -> bytes:
    """A plain synthetic PNG (a soft gradient), standing in for a resident's phone photo."""
    import struct
    import zlib

    rows = b"".join(
        b"\x00" + bytes(c for x in range(w) for c in (120 + x // 4, 140 + y // 3, 150))
        for y in range(h)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def _demo_audio(seconds: float = 6.0) -> bytes:
    """A quiet synthetic tone standing in for a recorded voice note."""
    import io
    import math
    import struct
    import wave

    rate = 8000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(1200 * math.sin(2 * math.pi * 220 * n / rate)))
                for n in range(int(rate * seconds))
            )
        )
    return buf.getvalue()


def _calls(s: Session, prop, now) -> None:
    """Invented recorded calls (decision 0052): a resident, a vendor, a caller not yet filed,
    and one where the caller asked us to stop recording. Numbers are in the 555 range."""

    def call(direction, party, agreement, number, minutes_ago, seconds, words, stop=None):
        at = now - timedelta(minutes=minutes_ago)
        mid = s.execute(
            text(
                "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
                "direction, purpose, to_value, from_value, body, status, provider, provider_id, "
                "created_at, created_by) VALUES (:p, :party, :a, 'voice', :d, 'account', :to, "
                ":fr, 'Recorded call', :st, 'demonstration', :pid, :at, :by) RETURNING id"
            ),
            {
                "p": prop,
                "party": party,
                "a": agreement,
                "d": direction,
                "to": number if direction == "out" else "+13135550100",
                "fr": "+13135550100" if direction == "out" else number,
                "st": "delivered" if direction == "out" else "received",
                "pid": f"CA-demo-{minutes_ago}",
                "at": at,
                "by": "Jordan Reyes" if direction == "out" else "call:" + number[-4:],
            },
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO comms.call (message_id, property_id, jurisdiction, all_party, "
                "notice, recorded, line_id, created_at) VALUES (:m, :p, 'US-MI', "
                "comms.all_party('US-MI'), comms.recording_notice(:p), true, :line, :at)"
            ),
            {"m": mid, "p": prop, "line": line, "at": at},
        )
        if stop:
            s.execute(
                text(
                    "INSERT INTO comms.call_stop (message_id, why, stopped_at, stopped_by) "
                    "VALUES (:m, :w, :at, 'Jordan Reyes')"
                ),
                {"m": mid, "w": stop, "at": at + timedelta(seconds=40)},
            )
        rid = s.execute(
            text(
                "INSERT INTO comms.call_recording (message_id, media_type, content, seconds, "
                "source, provider_id, recorded_at) VALUES (:m, 'audio/wav', :c, :sec, "
                "'provider', :r, :at) RETURNING id"
            ),
            {
                "m": mid,
                "c": _demo_audio(4.0),
                "sec": seconds,
                "r": f"RE-demo-{minutes_ago}",
                "at": at + timedelta(seconds=seconds),
            },
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO comms.call_transcript (recording_id, words, kind, engine, language, "
                "created_at) VALUES (:r, :w, 'machine', 'demonstration', 'en', :at)"
            ),
            {"r": rid, "w": words, "at": at + timedelta(seconds=seconds + 30)},
        )
        return mid

    line = s.execute(
        text(
            "INSERT INTO comms.line (property_id, number, label, forward_to) VALUES "
            "(:p, '+13135550100', 'Community office', '+13135550111') RETURNING id"
        ),
        {"p": prop},
    ).scalar_one()
    households = s.execute(
        text(
            "SELECT a.id, ap.party_id, cp.value FROM agreement.agreement a "
            "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
            "JOIN identity.contact_point cp ON cp.party_id = ap.party_id "
            "AND cp.channel = 'voice' WHERE a.property_id = :p AND a.status = 'active' "
            "ORDER BY a.reference LIMIT 3"
        ),
        {"p": prop},
    ).all()
    vendor = s.execute(
        text(
            "SELECT party_id, phone FROM service.vendor WHERE home_property_id = :p "
            "AND trade = 'plumbing' LIMIT 1"
        ),
        {"p": prop},
    ).first()
    if households:
        h = households[0]
        call(
            "out",
            h.party_id,
            h.id,
            h.value,
            95,
            142.0,
            "This call with Kingsbrook Estates is recorded and transcribed so that we both have "
            "an accurate record of what we discuss. Hi, it's Jordan from the "
            "office. I'm calling about the water shut-off on your street Thursday morning. It "
            "should be off from nine to eleven while the plumber replaces the curb valve. "
            "That's fine, thank you for letting me know. Will you text me when it's back on? "
            "Of course, you'll have a text the moment it's restored.",
        )
    if len(households) > 1:
        h = households[1]
        call(
            "in",
            h.party_id,
            h.id,
            h.value,
            300,
            61.0,
            "I wanted to ask about paying the rest of my balance on Friday instead of today. "
            "My card number is [card number withheld]. Actually, could we stop recording "
            "while I read the rest?",
            stop="The resident asked that the card details not be recorded.",
        )
    if vendor is not None:
        call(
            "out",
            vendor.party_id,
            None,
            vendor.phone,
            180,
            88.0,
            "Calling to confirm Thursday's curb valve replacement on Maple Court. Your crew "
            "arrives at eight forty-five, water off at nine, and the work order is on the "
            "portal. We'll be there at eight forty-five with the valve and a backhoe.",
        )
    call(
        "in",
        None,
        None,
        "+13135550177",
        40,
        47.0,
        "Hi, I saw a three bedroom home listed on your site and wanted to know if it's still "
        "available, and whether you allow two dogs. You can reach me at this number.",
    )


def _email(s: Session, prop, jordan) -> None:
    """An invented shared mailbox (decision 0055): a portfolio signature, a resident's email
    with a photo and the office's reply, a note to a vendor, and an inquiry from someone we do
    not know yet. Addresses are at .example."""
    from upp.comms import email as E
    from upp.comms.providers import Sender

    s.execute(
        text(
            "INSERT INTO comms.mailbox (property_id, address, label) "
            "VALUES (:p, 'office@kingsbrook.example', 'Community Office')"
        ),
        {"p": prop},
    )
    E.publish_signature(
        s,
        None,
        name="Portfolio Signature",
        body="{name}\n{title}\n{community}\n{phone} · {email}",
        disclaimer="This message and its attachments are for the people it is addressed to.",
        by="demo",
    )
    E.set_details(s, jordan, title="Community Manager", phone="(313) 555-0111")
    resident = s.execute(
        text(
            "SELECT ap.party_id, a.id, cp.value FROM agreement.agreement a "
            "JOIN agreement.agreement_party ap ON ap.agreement_id = a.id AND ap.role = 'lessee' "
            "JOIN identity.contact_point cp ON cp.party_id = ap.party_id AND cp.channel = "
            "'email' WHERE a.property_id = :p AND a.status NOT IN ('ended', 'cancelled') "
            "ORDER BY a.reference "
            "OFFSET 5 LIMIT 1"
        ),
        {"p": prop},
    ).first()
    if resident is not None:
        mid = s.execute(
            text(
                "SELECT comms.receive_email(:f, NULL, ARRAY['office@kingsbrook.example'], "
                "ARRAY[]::text[], 'Fence panel down after the storm', :t, "
                "'<storm-1@resident.example>', NULL, ARRAY[]::text[], false)"
            ),
            {
                "f": resident.value,
                "t": "Good morning. The wind last night knocked down the fence panel between "
                "our home and the walking path. A photo is attached. It is leaning onto the "
                "path, so someone could trip on it. Thank you.",
            },
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO comms.email_attachment (message_id, filename, media_type, content) "
                "VALUES (:m, 'fence-panel.png', 'image/png', :c)"
            ),
            {"m": mid, "c": _demo_photo()},
        )
        tid = s.execute(
            text("SELECT thread_id FROM comms.email WHERE message_id = :m"), {"m": mid}
        ).scalar_one()
        E.note(
            s,
            tid,
            "Grounds crew can set it back this afternoon; ask them to check the "
            "posts on both sides.",
            jordan,
        )
        E.send(
            s,
            Sender(),
            property_id=prop,
            by_party=jordan,
            subject="Re: Fence panel down after the storm",
            body="Thank you for letting us know, and for the photo. Our grounds team will have "
            "the panel back up by 4 PM today and will check the posts on either side. I will "
            "write once it is done.",
            thread_id=tid,
        )
    vendor = s.execute(
        text(
            "SELECT party_id FROM service.vendor WHERE home_property_id = :p AND email IS NOT "
            "NULL ORDER BY trade LIMIT 1"
        ),
        {"p": prop},
    ).scalar()
    if vendor is not None:
        E.send(
            s,
            Sender(),
            property_id=prop,
            by_party=jordan,
            subject="Certificate of insurance for 2027",
            body="Your certificate of insurance on file ends next month. Please send the "
            "renewed certificate, naming the community as additional insured, before your "
            "next visit.",
            party_id=vendor,
        )
    s.execute(
        text(
            "SELECT comms.receive_email('jamie.okafor@mail.example', 'Jamie Okafor', "
            "ARRAY['office@kingsbrook.example'], ARRAY[]::text[], 'Homes for sale?', :t, "
            "'<inquiry-1@mail.example>', NULL, ARRAY[]::text[], true)"
        ),
        {
            "t": "Hello, do you have any three bedroom homes for sale this spring, and what is "
            "the monthly site rent? We would like to visit on a Saturday."
        },
    )


def _request_details(s: Session, reported, asks) -> None:
    """How the residents asked us to come in (decision 0051). Synthetic only."""
    by_words = {
        words.split(".")[0][:24]: (issue.id, h.party_id)
        for issue, (h, _, words, _) in zip(reported, asks, strict=True)
    }
    spigot = by_words.get("The outdoor spigot by th")
    light = by_words.get("The streetlight in front")
    if spigot is not None:
        s.execute(
            text(
                "INSERT INTO service.issue_access (issue_id, entry, windows, pets, note, "
                "by_party) VALUES (:i, 'may_enter', ARRAY['weekday_morning', "
                "'saturday_morning'], NULL, 'The spigot is on the driveway side; no need to "
                "come inside.', :b)"
            ),
            {"i": spigot[0], "b": spigot[1]},
        )
        s.execute(
            text(
                "INSERT INTO service.issue_photo (issue_id, stage, media_type, content, "
                "by_party) VALUES (:i, 'before', 'image/png', :c, :b)"
            ),
            {"i": spigot[0], "c": _demo_photo(), "b": spigot[1]},
        )
    if spigot is not None:
        vid = s.execute(
            text(
                "INSERT INTO service.issue_voice (issue_id, media_type, content, seconds, "
                "by_party) VALUES (:i, 'audio/wav', :c, 6.0, :b) RETURNING id"
            ),
            {"i": spigot[0], "c": _demo_audio(6.0), "b": spigot[1]},
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO service.voice_transcript (voice_id, words, kind, engine, language) "
                "VALUES (:v, :w, 'machine', 'demonstration', 'en')"
            ),
            {
                "v": vid,
                "w": "It's the spigot on the left side of the driveway, by the downspout. "
                "It drips even when the handle is turned all the way.",
            },
        )
    if light is not None:
        s.execute(
            text(
                "INSERT INTO service.issue_access (issue_id, entry, windows, pets, note, "
                "by_party) VALUES (:i, 'call_first', ARRAY['weekday_evening'], "
                "'A friendly beagle named Rosie', NULL, :b)"
            ),
            {"i": light[0], "b": light[1]},
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args(argv)
    if environment() not in ("development", "test"):
        print("The demonstration builds only in development or test.", file=sys.stderr)
        return 2
    plain = make_engine()
    with plain.connect() as c:
        exists = c.execute(
            text("SELECT EXISTS (SELECT 1 FROM entity.entity WHERE shortcode = :s)"),
            {"s": SHORTCODE},
        ).scalar()
    if exists:
        print("The demonstration community already exists. Use a fresh database.")
        return 1
    ledger = ledger_engine()
    result = build(plain, ledger)
    build_companions(plain, ledger)
    from upp.locale.seed import approve_for_demo, load_drafts

    with plain.begin() as c:
        load_drafts(c, "es")
        approve_for_demo(c, "es")
    print("Synthetic Kingsbrook is ready. Password for every sign-in:", PASSWORD)
    print("  Team console:    jordan@kingsbrook.example")
    print(f"  Principal:       {PRINCIPAL} (every right: entities, properties, fields)")
    print(f"  Controller:      {CONTROLLER} (approves and issues vendor payments)")
    print(f"  Asset manager:   {ASSET_MANAGER} (all three communities)")
    for vendor, _, _, login in VENDOR_LOGINS:
        print(f"  Vendor portal, {vendor}: {login}")
    for login, h in result["logins"][:5]:
        print(f"  Resident, {h.code}: {login}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
