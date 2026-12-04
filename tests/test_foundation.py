import uuid

from sqlalchemy import text


def test_uuid_v7_has_version_and_variant(session):
    value = session.execute(text("SELECT governance.uuid_v7()")).scalar_one()
    u = uuid.UUID(str(value))
    assert u.version == 7
    assert u.variant == uuid.RFC_4122


def test_uuid_v7_sorts_by_creation(session):
    values = [
        session.execute(text("SELECT governance.uuid_v7(), pg_sleep(0.002)")).first()[0]
        for _ in range(5)
    ]
    assert values == sorted(values)


def test_domain_schemas_exist(session):
    names = set(
        session.execute(text("SELECT schema_name FROM information_schema.schemata")).scalars()
    )
    expected = {"governance", "entity", "identity", "inventory", "agreement", "ledger"}
    assert expected | {"service"} <= names
