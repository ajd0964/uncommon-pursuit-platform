"""Privacy controls (migration 0008, decision 0004): the D16 §03 Question 2 launch evidence.

Each test states the control it proves. Row-level security is exercised as the doors will
exercise it: as the upp_app role, carrying the token a real sign-in returned.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.conftest import as_role, db_raises
from tests.ledger_helpers import open_books, rent_and_payment
from tests.test_inventory import build_community
from upp import crypto
from upp.config import SecretMissing
from upp.entity import EntityKind, create_entity
from upp.identity import secrets
from upp.identity.service import (
    SignIn,
    create_account,
    create_person,
    end_role,
    enroll_totp,
    grant_role,
    reseal_totp_secrets,
    sign_in,
    sign_out,
)
from upp.ledger.engine import PUBLIC_DEFAULT_SALT, configure_ledger_salt, ledger_session

FAST = 2**4
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def q(session, sql, **params):
    return session.execute(text(sql), params)


def count(session, table):
    return q(session, f"SELECT count(*) FROM {table}").scalar_one()


def _second_property(session):
    prop = create_entity(
        session, shortcode="MAPL", legal_name="Maple Grove", kind=EntityKind.PROPERTY
    ).id
    q(
        session,
        "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, address_line1, "
        "locality, region, postal_code, jurisdiction, time_zone) VALUES (:e, 'multifamily', "
        "'2 Elm St', 'Othertown', 'MI', '48001', 'US-MI', 'America/Detroit')",
        e=prop,
    )
    lot = q(
        session,
        "INSERT INTO inventory.space (property_id, space_type, code, occupancy_modes) "
        "VALUES (:p, 'building', 'BLDG-1', '{}') RETURNING id",
        p=prop,
    ).scalar_one()
    return prop, lot


def _signed_in(session, given, family, login, role, entity) -> tuple:
    """A person with a role, an account without a second factor, and a live session token."""
    p = create_person(session, given, family, registered_at=entity)
    role_id = grant_role(session, p, role, entity, start=T0)
    acct = create_account(session, p, login, "a long pass phrase", n=FAST)
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=acct)
    with as_role(session, "upp_auth"):
        result = sign_in(session, login, "a long pass phrase")
    assert result.outcome == SignIn.OK
    return p, role_id, result.session_token


@pytest.fixture
def world(session):
    """Kingsbrook and a second property, each with a resident; a Kingsbrook team member."""
    ke = build_community(session)
    kp = ke["property"]
    mp, unit = _second_property(session)
    ke_resident = create_person(session, "Avery", "Stone", registered_at=kp)
    grant_role(session, ke_resident, "resident", kp, start=T0)
    mp_resident = create_person(session, "Riley", "Moss", registered_at=mp)
    grant_role(session, mp_resident, "resident", mp, start=T0)
    q(
        session,
        "INSERT INTO identity.dossier_entry (party_id, audience, category, body, source, "
        "retention_class) VALUES (:p, 'resident', 'operational', 'Prefers morning visits', "
        "'office', 'resident-preference')",
        p=ke_resident,
    )
    member, member_role, token = _signed_in(
        session, "Jordan", "Blake", "jordan@example.com", "team_member", kp
    )
    return {
        "ke": ke,
        "kp": kp,
        "mp": mp,
        "unit": unit,
        "ke_resident": ke_resident,
        "mp_resident": mp_resident,
        "member": member,
        "member_role": member_role,
        "token": token,
    }


# Row-level security ---------------------------------------------------------------------


def test_without_a_session_the_doors_see_no_one(session, world):
    with as_role(session, "upp_app"):
        assert count(session, "identity.party") == 0
        assert count(session, "inventory.space") == 0
        assert count(session, "identity.dossier_entry") == 0


def test_a_forged_token_sees_no_one(session, world):
    with as_role(session, "upp_app", "not-a-real-token"):
        assert count(session, "identity.party") == 0


def test_a_team_sees_its_own_property_and_no_other(session, world):
    with as_role(session, "upp_app", world["token"]):
        people = {r[0] for r in q(session, "SELECT id FROM identity.party")}
        assert world["ke_resident"] in people
        assert world["member"] in people
        assert world["mp_resident"] not in people
        props = {r[0] for r in q(session, "SELECT DISTINCT property_id FROM inventory.space")}
        assert props == {world["kp"]}
        assert count(session, "identity.dossier_entry") == 1


def test_a_team_cannot_register_a_person_or_a_space_at_another_property(session, world):
    with as_role(session, "upp_app", world["token"]):
        p = create_person(session, "New", "Prospect", registered_at=world["kp"])
        assert p is not None
        with db_raises(session, ProgrammingError, "row-level security"):
            create_person(session, "Other", "Prospect", registered_at=world["mp"])
        with db_raises(session, ProgrammingError, "row-level security"):
            q(
                session,
                "INSERT INTO inventory.space (property_id, space_type, code) "
                "VALUES (:p, 'building', 'BLDG-9')",
                p=world["mp"],
            )
        with db_raises(session, ProgrammingError, "row-level security"):
            grant_role(session, world["member"], "team_member", world["mp"], start=T0)


def test_a_team_cannot_change_another_propertys_records(session, world):
    with as_role(session, "upp_app", world["token"]):
        changed = q(
            session,
            "UPDATE identity.party SET preferred_name = 'x' WHERE id = :p",
            p=world["mp_resident"],
        ).rowcount
        assert changed == 0


def test_a_resident_sees_their_own_record_but_not_neighbours_or_their_dossier(session, world):
    kp = world["kp"]
    resident, _, token = _signed_in(session, "Casey", "Lane", "casey@example.com", "resident", kp)
    q(
        session,
        "INSERT INTO identity.dossier_entry (party_id, audience, category, body, source, "
        "retention_class) VALUES (:p, 'resident', 'operational', 'Has a dog', 'office', "
        "'resident-preference')",
        p=resident,
    )
    with as_role(session, "upp_app", token):
        people = {r[0] for r in q(session, "SELECT id FROM identity.party")}
        assert people == {resident}
        assert count(session, "identity.dossier_entry") == 0
        assert count(session, "inventory.space") == 0


def test_access_ends_with_the_last_role_and_with_sign_out(session, world):
    with as_role(session, "upp_app", world["token"]):
        assert count(session, "identity.party") > 0
    sign_out(session, world["token"])
    with as_role(session, "upp_app", world["token"]):
        assert count(session, "identity.party") == 0

    _, role, token = _signed_in(
        session, "Morgan", "Hale", "morgan@example.com", "team_member", world["kp"]
    )
    with as_role(session, "upp_app", token):
        assert count(session, "identity.party") > 0
    end_role(session, role, at=datetime.now(UTC) - timedelta(minutes=1))
    with as_role(session, "upp_app", token):
        assert count(session, "identity.party") == 0


def test_a_session_expires(session, world):
    q(
        session,
        "UPDATE identity.app_session SET created_at = now() - interval '1 day', "
        "expires_at = now() - interval '1 day' + interval '1 second'",
    )
    with as_role(session, "upp_app", world["token"]):
        assert count(session, "identity.party") == 0


def test_only_a_digest_of_the_session_token_is_stored(session, world):
    stored = q(session, "SELECT token_hash FROM identity.app_session").scalars().all()
    assert all(world["token"].encode() not in bytes(h) for h in stored)
    assert all(len(bytes(h)) == 32 for h in stored)


# Sign-in secrets --------------------------------------------------------------------------


def test_the_doors_cannot_read_password_hashes_or_second_factor_secrets(session, world):
    with as_role(session, "upp_app", world["token"]):
        assert count(session, "identity.user_account") >= 1  # the visible columns
        with db_raises(session, ProgrammingError, "permission denied"):
            q(session, "SELECT password_hash FROM identity.user_account")
        with db_raises(session, ProgrammingError, "permission denied"):
            q(session, "SELECT secret FROM identity.authenticator")
        with db_raises(session, ProgrammingError, "permission denied"):
            q(session, "SELECT token_hash FROM identity.app_session")


def test_second_factor_secrets_are_stored_sealed_and_bound_to_their_account(session, world):
    acct = q(
        session, "SELECT id FROM identity.user_account WHERE party_id = :p", p=world["member"]
    ).scalar_one()
    with as_role(session, "upp_auth"):
        auth, secret = enroll_totp(session, acct)
        stored = bytes(
            q(
                session, "SELECT secret FROM identity.authenticator WHERE id = :a", a=auth
            ).scalar_one()
        )
    assert stored.startswith(crypto.MARKER)
    assert secret not in stored
    binding = b"identity.authenticator:" + acct.bytes
    assert crypto.open_sealed(stored, bound_to=binding) == secret
    other = b"identity.authenticator:" + world["member"].bytes
    with pytest.raises(crypto.SealError):
        crypto.open_sealed(stored, bound_to=other)


def test_the_database_refuses_a_plaintext_second_factor_secret(session, world):
    acct = q(
        session, "SELECT id FROM identity.user_account WHERE party_id = :p", p=world["member"]
    ).scalar_one()
    with db_raises(session, DBAPIError, "authenticator_secret_sealed"):
        q(
            session,
            "INSERT INTO identity.authenticator (user_account_id, kind, secret) "
            "VALUES (:a, 'totp', :s)",
            a=acct,
            s=secrets.new_totp_secret(),
        )


def test_two_factor_sign_in_works_on_sealed_secrets_and_survives_key_rotation(
    session, world, monkeypatch
):
    acct = q(
        session, "SELECT id FROM identity.user_account WHERE party_id = :p", p=world["member"]
    ).scalar_one()
    q(session, "UPDATE identity.user_account SET mfa_required = true WHERE id = :a", a=acct)
    now = datetime.now(UTC)
    with as_role(session, "upp_auth"):
        auth, secret = enroll_totp(session, acct)
        q(session, "UPDATE identity.authenticator SET confirmed_at = now() WHERE id = :a", a=auth)

        old = crypto.key_ring()
        new_key = base64.b64encode(b"k" * 32).decode()
        old_spec = ",".join(f"{k}:{base64.b64encode(v).decode()}" for k, v in old.keys.items())
        monkeypatch.setenv("UPP_DATA_KEYS", f"k2:{new_key},{old_spec}")
        assert reseal_totp_secrets(session) == 1
        assert reseal_totp_secrets(session) == 0
        stored = bytes(
            q(
                session, "SELECT secret FROM identity.authenticator WHERE id = :a", a=auth
            ).scalar_one()
        )
        assert crypto.key_id(stored) == "k2"

        monkeypatch.setenv("UPP_DATA_KEYS", f"k2:{new_key}")  # the old key is gone
        code = secrets.totp(secret, secrets.totp_step(now.timestamp()))
        result = sign_in(session, "jordan@example.com", "a long pass phrase", code, now=now)
    assert result.outcome == SignIn.OK


def test_production_refuses_missing_or_development_data_keys(monkeypatch):
    monkeypatch.setenv("UPP_ENV", "production")
    monkeypatch.delenv("UPP_DATA_KEYS", raising=False)
    with pytest.raises(SecretMissing):
        crypto.key_ring()
    monkeypatch.setenv("UPP_DATA_KEYS", crypto._DEV_KEYS)
    with pytest.raises(SecretMissing):
        crypto.key_ring()
    monkeypatch.setenv("UPP_DATA_KEYS", "prod1:" + base64.b64encode(b"p" * 32).decode())
    assert crypto.key_ring().active == "prod1"


def test_an_unset_environment_is_treated_as_production(monkeypatch):
    monkeypatch.delenv("UPP_ENV", raising=False)
    monkeypatch.delenv("UPP_DATA_KEYS", raising=False)
    with pytest.raises(SecretMissing):
        crypto.key_ring()


def test_secrets_can_be_read_from_a_mounted_file(monkeypatch, tmp_path):
    f = tmp_path / "keys"
    f.write_text("file1:" + base64.b64encode(b"f" * 32).decode() + "\n")
    monkeypatch.setenv("UPP_ENV", "production")
    monkeypatch.delenv("UPP_DATA_KEYS", raising=False)
    monkeypatch.setenv("UPP_DATA_KEYS_FILE", str(f))
    assert crypto.key_ring().active == "file1"


# Ledger salt ------------------------------------------------------------------------------


@pytest.fixture
def restore_salt():
    from python_accounting.config import config

    before = dict(config.hashing)
    yield config
    config.hashing.update(before)


def test_production_requires_a_secret_ledger_salt(monkeypatch, restore_salt):
    monkeypatch.setenv("UPP_ENV", "production")
    monkeypatch.delenv("UPP_LEDGER_SALT", raising=False)
    with pytest.raises(SecretMissing):
        configure_ledger_salt()
    monkeypatch.setenv("UPP_LEDGER_SALT", PUBLIC_DEFAULT_SALT)
    with pytest.raises(SecretMissing):
        configure_ledger_salt()
    monkeypatch.setenv("UPP_LEDGER_SALT", "too short")
    with pytest.raises(SecretMissing):
        configure_ledger_salt()
    good = "a-per-environment-salt-of-sufficient-length"
    monkeypatch.setenv("UPP_LEDGER_SALT", good)
    configure_ledger_salt()
    assert restore_salt.hashing["salt"] == good


def test_development_may_use_the_library_default_salt(monkeypatch, restore_salt):
    monkeypatch.setenv("UPP_ENV", "development")
    monkeypatch.delenv("UPP_LEDGER_SALT", raising=False)
    configure_ledger_salt()
    assert restore_salt.hashing["salt"] == PUBLIC_DEFAULT_SALT


# Ledger rows by property --------------------------------------------------------------------


def test_a_team_sees_only_its_own_entitys_books(ledger_db, ledger_url):
    """Two entities post on one journal; each team reads only its own lines, including
    through the journal_line view, and the chain verifier still sees the whole chain."""
    engine, s = ledger_db
    ke_books = open_books(s, "Kingsbrook Estates")
    rent_and_payment(s, ke_books)
    s2 = ledger_session(engine)  # a library session is scoped to one entity
    try:
        other_books = open_books(s2, "Maple Grove")
        rent_and_payment(s2, other_books)
        other_id = other_books.entity.id
    finally:
        s2.close()

    from sqlalchemy.orm import Session

    with Session(engine) as ps:
        ke = create_entity(
            ps,
            shortcode="KE",
            legal_name="Kingsbrook Estates MHC - Michigan, LLC",
            kind=EntityKind.SPE,
        ).id
        mp = create_entity(
            ps, shortcode="MAPL", legal_name="Maple Grove LLC", kind=EntityKind.SPE
        ).id
        for ent, ledger_id in ((ke, ke_books.entity.id), (mp, other_id)):
            q(
                ps,
                "INSERT INTO ledger.entity_book (entity_id, ledger_entity_id) VALUES (:e, :l)",
                e=ent,
                l=ledger_id,
            )
        _, _, token = _signed_in(ps, "Jordan", "Blake", "jordan@example.com", "team_member", ke)
        ps.commit()

    app = create_engine(ledger_url.render_as_string(hide_password=False))

    @event.listens_for(app, "connect")
    def _role(dbapi_connection, _):
        with dbapi_connection.cursor() as cur:
            cur.execute("SET ROLE upp_app")

    try:
        with app.begin() as c:
            assert c.execute(text("SELECT count(*) FROM ledger.ledger")).scalar_one() == 0
            c.execute(text("SELECT set_config('upp.session', :t, true)"), {"t": token})
            entities = {
                r[0] for r in c.execute(text("SELECT DISTINCT entity_id FROM ledger.ledger"))
            }
            assert entities == {ke_books.entity.id}
            assert (
                c.execute(
                    text("SELECT count(DISTINCT entity_id) FROM ledger.journal_line")
                ).scalar_one()
                == 1
            )
            assert c.execute(text("SELECT count(*) FROM ledger.verify_chain()")).scalar_one() == 0
    finally:
        app.dispose()


def test_a_team_cannot_turn_off_a_second_factor_or_move_a_record(session, world):
    with as_role(session, "upp_app", world["token"]):
        with db_raises(session, ProgrammingError, "permission denied"):
            q(session, "UPDATE identity.user_account SET mfa_required = false")
        with db_raises(session, ProgrammingError, "permission denied"):
            q(session, "UPDATE identity.user_account SET password_hash = '$scrypt$x'")
        with db_raises(session, ProgrammingError, "permission denied"):
            q(
                session,
                "UPDATE identity.party SET registered_entity_id = :m WHERE id = :p",
                m=world["mp"],
                p=world["ke_resident"],
            )
        assert (
            q(
                session,
                "UPDATE identity.user_account SET disabled_at = now() WHERE party_id = :p",
                p=world["member"],
            ).rowcount
            == 1
        )
