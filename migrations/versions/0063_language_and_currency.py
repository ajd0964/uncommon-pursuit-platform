"""Languages and currencies (decision 0068).

Language (D04 Language Access During Residency, D03 Language and Cultural Accommodation,
D16 Rule 5, D15 Vocabulary Standard):

- `locale.language`: the languages the platform knows, with direction for right-to-left
  scripts. `offered` languages are offered at every door of every property alike.
- `locale.preference`: the primary and secondary language a person chose, by their own hand
  or by a team member at their spoken request. Either may be a language not yet offered;
  the door uses the first of the two that is offered, else English. Append-only; the
  latest stands. Never filled from the sealed Rent Manager Primary Language (decision 0053).
- `locale.message`: every translated string, keyed by its English source. A machine draft
  reaches no one: only a string approved by a person other than its drafter is shown.
- `locale.glossary`: each language's prohibited words (D15). Approval refuses them.

Currency (ASC 830; no canon provision):

- `fx.currency`: ISO 4217 codes and minor units.
- `fx.entity_currency`: each entity's functional and reporting currency (USD when absent).
- `fx.rate`: exchange rates by kind (spot, average, closing, historical) and date.
  Append-only; for one day and kind the latest recorded stands.
- `fx.account_currency`: a ledger account held in a foreign currency.
- `fx.posting`: the original currency, amount and rate beside a ledger posting.
- `fx.revaluation` and `fx.revaluation_line`: each restatement of foreign-currency
  monetary accounts at the closing rate, and its journal entry.
- `fx.equity_history`: the reporting-currency amount of each equity balance at its
  historical rate, for translation.
"""

from __future__ import annotations

from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA locale;
    CREATE SCHEMA fx;
    GRANT USAGE ON SCHEMA locale, fx TO upp_app, upp_ledger_writer;

    -- Languages ------------------------------------------------------------------------

    CREATE TABLE locale.language (
        tag          text PRIMARY KEY CHECK (tag ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
        english_name text NOT NULL CHECK (btrim(english_name) <> ''),
        native_name  text NOT NULL CHECK (btrim(native_name) <> ''),
        direction    text NOT NULL DEFAULT 'ltr' CHECK (direction IN ('ltr', 'rtl')),
        offered      boolean NOT NULL DEFAULT false,
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    COMMENT ON TABLE locale.language IS
        'Languages the platform knows. Offered languages are offered at every door of every '
        'property alike (HUD LEP guidance 2016-09-15: no language is singled out).';
    CREATE TRIGGER language_audit AFTER INSERT OR UPDATE OR DELETE ON locale.language
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    INSERT INTO locale.language (tag, english_name, native_name, direction, offered) VALUES
        ('en', 'English', 'English', 'ltr', true),
        ('es', 'Spanish', 'Español', 'ltr', true),
        ('ar', 'Arabic', 'العربية', 'rtl', false),
        ('zh-Hans', 'Chinese (Simplified)', '中文（简体）', 'ltr', false),
        ('vi', 'Vietnamese', 'Tiếng Việt', 'ltr', false),
        ('ko', 'Korean', '한국어', 'ltr', false),
        ('tl', 'Tagalog', 'Tagalog', 'ltr', false),
        ('fr', 'French', 'Français', 'ltr', false),
        ('pl', 'Polish', 'Polski', 'ltr', false),
        ('ru', 'Russian', 'Русский', 'ltr', false),
        ('uk', 'Ukrainian', 'Українська', 'ltr', false),
        ('sq', 'Albanian', 'Shqip', 'ltr', false),
        ('bn', 'Bengali', 'বাংলা', 'ltr', false),
        ('hi', 'Hindi', 'हिन्दी', 'ltr', false),
        ('pt', 'Portuguese', 'Português', 'ltr', false),
        ('hy', 'Armenian', 'Հայերեն', 'ltr', false),
        ('ase', 'American Sign Language', 'ASL', 'ltr', false);

    -- Who is acting: the named actor of a system job, else the signed-in person.
    CREATE FUNCTION locale.who() RETURNS text LANGUAGE sql STABLE AS $$
        SELECT coalesce(governance.current_actor(), (governance.actor_party())::text, 'system')
    $$;

    CREATE TABLE locale.preference (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        language     text NOT NULL REFERENCES locale.language (tag),
        secondary    text REFERENCES locale.language (tag),
        set_by       text NOT NULL CHECK (set_by IN ('self', 'team_at_request')),
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text DEFAULT governance.current_actor(),
        CHECK (secondary IS NULL OR secondary <> language)
    );
    CREATE INDEX preference_party ON locale.preference (party_id, recorded_at DESC);
    COMMENT ON TABLE locale.preference IS
        'The primary and secondary language a person chose. Their own choice, or recorded '
        'by a team member at their spoken request; never inferred, never taken from the '
        'sealed vault. Either may be a language not yet offered: the door and messages use '
        'the first of the two that is offered, else English. Append-only; the latest stands.';

    CREATE FUNCTION locale.append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only; record a new row instead', TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END $$;
    CREATE TRIGGER preference_append_only BEFORE UPDATE OR DELETE ON locale.preference
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();
    CREATE TRIGGER preference_audit AFTER INSERT ON locale.preference
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- A person's own choice is theirs to record; a team member records one only for a
    -- person their scope reaches, and only as made at that person's request (policy below).

    CREATE TABLE locale.message (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        language     text NOT NULL REFERENCES locale.language (tag),
        msgid        text NOT NULL CHECK (btrim(msgid) <> ''),
        context      text NOT NULL DEFAULT '',
        -- Translations are drawn as safe text, so no markup may enter through one.
        msgstr       text NOT NULL CHECK (btrim(msgstr) <> '' AND msgstr !~ '[<>]'),
        status       text NOT NULL DEFAULT 'draft'
                         CHECK (status IN ('draft', 'approved', 'retired')),
        source       text NOT NULL CHECK (source IN ('machine', 'translator', 'team')),
        canon_text   boolean NOT NULL DEFAULT false,
        drafted_by   text NOT NULL DEFAULT locale.who(),
        approved_by  text,
        approved_at  timestamptz,
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (language <> 'en'),
        CHECK ((status = 'draft') = (approved_by IS NULL)
               OR (status = 'retired')),
        CHECK (approved_by IS NULL OR approved_by <> drafted_by)
    );
    CREATE UNIQUE INDEX message_one_approved ON locale.message (language, context, msgid)
        WHERE status = 'approved';
    CREATE INDEX message_lookup ON locale.message (language, status);
    COMMENT ON TABLE locale.message IS
        'Translated strings keyed by their English source. Drafts reach no one (D16 Rule 5); '
        'a string is shown once a person other than its drafter approves it. A translation '
        'of canon text is a courtesy translation: the English governs.';

    -- Only the status moves (draft -> approved -> retired, or draft -> retired); the words
    -- are fixed once written, and a prohibited glossary word blocks approval.
    CREATE TABLE locale.glossary (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        language    text NOT NULL REFERENCES locale.language (tag),
        term        text NOT NULL CHECK (btrim(term) <> ''),
        rule        text NOT NULL DEFAULT 'prohibited' CHECK (rule IN ('prohibited')),
        instead     text,
        source      text NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (language, term)
    );
    COMMENT ON TABLE locale.glossary IS
        'Each language''s prohibited words, from the D15 Vocabulary Standard (resident, not '
        'tenant; home, not unit; concern, not complaint). Approval refuses a string using one.';
    CREATE TRIGGER glossary_audit AFTER INSERT OR UPDATE OR DELETE ON locale.glossary
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    INSERT INTO locale.glossary (language, term, instead, source) VALUES
        ('es', 'inquilino', 'residente', 'D15 v80 Vocabulary Standard: resident, not tenant'),
        ('es', 'inquilina', 'residente', 'D15 v80 Vocabulary Standard: resident, not tenant'),
        ('es', 'inquilinos', 'residentes', 'D15 v80 Vocabulary Standard: resident, not tenant'),
        ('es', 'arrendatario', 'residente', 'D15 v80 Vocabulary Standard: resident, not tenant'),
        ('es', 'queja', 'inquietud', 'D15 v80 Vocabulary Standard: concern, not complaint'),
        ('es', 'quejas', 'inquietudes', 'D15 v80 Vocabulary Standard: concern, not complaint'),
        ('es', 'unidad', 'hogar', 'D15 v80 Vocabulary Standard: home, not unit'),
        ('es', 'morosidad', 'saldo pendiente',
         'D15 v80 Vocabulary Standard: open balance, not past due'),
        ('es', 'administración', 'el equipo', 'D16 v80 vocabulary: no "management"');

    CREATE FUNCTION locale.message_change() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        hit text;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a translation is retired, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF TG_OP = 'UPDATE' THEN
            IF (NEW.language, NEW.msgid, NEW.context, NEW.msgstr, NEW.source, NEW.canon_text,
                NEW.drafted_by, NEW.recorded_at)
               IS DISTINCT FROM
               (OLD.language, OLD.msgid, OLD.context, OLD.msgstr, OLD.source, OLD.canon_text,
                OLD.drafted_by, OLD.recorded_at) THEN
                RAISE EXCEPTION 'a translation''s words are fixed; record a new draft instead'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.status = 'retired'
               OR (OLD.status = 'approved' AND NEW.status = 'draft') THEN
                RAISE EXCEPTION 'a translation moves from draft to approved to retired only'
                    USING ERRCODE = 'restrict_violation';
            END IF;
        END IF;
        IF NEW.status = 'approved' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
            SELECT g.term INTO hit FROM locale.glossary g
             WHERE g.language = NEW.language AND g.rule = 'prohibited'
               AND NEW.msgstr ~* ('(^|[^[:alpha:]])' || g.term || '($|[^[:alpha:]])')
             LIMIT 1;
            IF hit IS NOT NULL THEN
                RAISE EXCEPTION 'the translation uses "%", which the glossary does not allow', hit
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.approved_by := coalesce(NEW.approved_by, locale.who());
            NEW.approved_at := coalesce(NEW.approved_at, clock_timestamp());
            IF NEW.approved_by IS NULL OR NEW.approved_by = NEW.drafted_by THEN
                RAISE EXCEPTION 'a translation is approved by a person other than its drafter'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER message_change BEFORE INSERT OR UPDATE OR DELETE ON locale.message
        FOR EACH ROW EXECUTE FUNCTION locale.message_change();
    CREATE TRIGGER message_audit AFTER INSERT OR UPDATE ON locale.message
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT ON locale.language, locale.glossary, locale.message TO upp_app,
        upp_ledger_writer;
    GRANT SELECT, INSERT ON locale.preference TO upp_app, upp_ledger_writer;
    GRANT INSERT, UPDATE ON locale.message TO upp_app, upp_ledger_writer;

    ALTER TABLE locale.preference ENABLE ROW LEVEL SECURITY;
    CREATE POLICY preference_self_or_team ON locale.preference TO upp_app
        USING (identity.party_visible(party_id))
        WITH CHECK (
            (party_id = (SELECT governance.actor_party()) AND set_by = 'self')
            OR (party_id <> (SELECT governance.actor_party())
                AND set_by = 'team_at_request' AND identity.party_visible(party_id)));
    CREATE POLICY preference_writer ON locale.preference TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- Currencies -----------------------------------------------------------------------

    CREATE TABLE fx.currency (
        code        char(3) PRIMARY KEY CHECK (code ~ '^[A-Z]{3}$'),
        name        text NOT NULL,
        minor_units smallint NOT NULL CHECK (minor_units BETWEEN 0 AND 4),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    COMMENT ON TABLE fx.currency IS 'ISO 4217 currencies and their minor units.';
    INSERT INTO fx.currency (code, name, minor_units) VALUES
        ('USD', 'US dollar', 2), ('CAD', 'Canadian dollar', 2), ('MXN', 'Mexican peso', 2),
        ('EUR', 'Euro', 2), ('GBP', 'Pound sterling', 2), ('CHF', 'Swiss franc', 2),
        ('JPY', 'Yen', 0), ('CNY', 'Yuan renminbi', 2), ('KRW', 'Won', 0),
        ('INR', 'Indian rupee', 2), ('AED', 'UAE dirham', 2), ('SAR', 'Saudi riyal', 2),
        ('KWD', 'Kuwaiti dinar', 3), ('BHD', 'Bahraini dinar', 3), ('ILS', 'New Israeli sheqel', 2),
        ('AMD', 'Armenian dram', 2), ('AUD', 'Australian dollar', 2), ('BRL', 'Brazilian real', 2),
        ('PHP', 'Philippine peso', 2), ('VND', 'Dong', 0);

    CREATE TABLE fx.entity_currency (
        entity_id   uuid PRIMARY KEY REFERENCES entity.entity (id),
        functional  char(3) NOT NULL REFERENCES fx.currency (code),
        reporting   char(3) NOT NULL REFERENCES fx.currency (code),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE fx.entity_currency IS
        'Each entity''s functional currency (ASC 830: the currency of its primary economic '
        'environment) and reporting currency. An entity without a row is USD and USD.';
    CREATE TRIGGER entity_currency_audit AFTER INSERT OR UPDATE OR DELETE ON fx.entity_currency
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- A functional currency cannot change once the entity's books hold postings: a change
    -- under ASC 830 is prospective and needs its own procedure.
    CREATE FUNCTION fx.entity_currency_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' OR NEW.functional IS DISTINCT FROM OLD.functional THEN
            IF EXISTS (SELECT 1 FROM ledger.journal_line j
                        WHERE j.entity_id = OLD.entity_id LIMIT 1) THEN
                RAISE EXCEPTION 'the functional currency of an entity with postings is fixed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
        END IF;
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    END $$;
    CREATE TRIGGER entity_currency_change BEFORE UPDATE OR DELETE ON fx.entity_currency
        FOR EACH ROW EXECUTE FUNCTION fx.entity_currency_change();

    CREATE FUNCTION fx.functional_of(e uuid) RETURNS char(3) LANGUAGE sql STABLE AS $$
        SELECT coalesce((SELECT functional FROM fx.entity_currency WHERE entity_id = e), 'USD')
    $$;
    CREATE FUNCTION fx.reporting_of(e uuid) RETURNS char(3) LANGUAGE sql STABLE AS $$
        SELECT coalesce((SELECT reporting FROM fx.entity_currency WHERE entity_id = e), 'USD')
    $$;

    CREATE TABLE fx.rate (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        base        char(3) NOT NULL REFERENCES fx.currency (code),
        quote       char(3) NOT NULL REFERENCES fx.currency (code),
        kind        text NOT NULL CHECK (kind IN ('spot', 'average', 'closing', 'historical')),
        as_of       date NOT NULL,
        rate        numeric(24, 12) NOT NULL CHECK (rate > 0),
        source      text NOT NULL CHECK (btrim(source) <> ''),
        source_ref  text,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor(),
        CHECK (base <> quote)
    );
    CREATE INDEX rate_lookup ON fx.rate (base, quote, kind, as_of DESC, recorded_at DESC);
    COMMENT ON TABLE fx.rate IS
        'Exchange rates: one unit of base buys `rate` units of quote. Append-only; for a day '
        'and kind the latest recorded stands, so a correction is a new row.';
    CREATE TRIGGER rate_append_only BEFORE UPDATE OR DELETE ON fx.rate
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();
    CREATE TRIGGER rate_audit AFTER INSERT ON fx.rate
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fx.account_currency (
        ledger_account_id integer PRIMARY KEY REFERENCES ledger.account (id),
        currency          char(3) NOT NULL REFERENCES fx.currency (code),
        monetary          boolean NOT NULL DEFAULT true,
        recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by       text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE fx.account_currency IS
        'A ledger account held in a currency other than its entity''s functional currency. '
        'Monetary accounts are restated at the closing rate (ASC 830-20-35-2); non-monetary '
        'ones keep their historical rate.';
    CREATE TRIGGER account_currency_append_only BEFORE UPDATE OR DELETE ON fx.account_currency
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();

    CREATE TABLE fx.posting (
        transaction_id    integer NOT NULL REFERENCES ledger.transaction (id),
        ledger_account_id integer NOT NULL REFERENCES ledger.account (id),
        currency          char(3) NOT NULL REFERENCES fx.currency (code),
        foreign_amount    numeric(20, 4) NOT NULL,
        rate              numeric(24, 12) NOT NULL CHECK (rate > 0),
        rate_id           uuid REFERENCES fx.rate (id),
        functional_amount numeric(20, 4) NOT NULL,
        recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (transaction_id, ledger_account_id)
    );
    COMMENT ON TABLE fx.posting IS
        'The foreign side of a ledger posting: original currency and signed amount (debit '
        'positive), the rate used and the functional amount the ledger holds.';
    CREATE TRIGGER posting_append_only BEFORE UPDATE OR DELETE ON fx.posting
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();

    CREATE TABLE fx.revaluation (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id      uuid NOT NULL REFERENCES entity.entity (id),
        as_of          date NOT NULL,
        net            numeric(20, 4) NOT NULL,
        recorded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by    text DEFAULT governance.current_actor()
    );
    CREATE TABLE fx.revaluation_line (
        revaluation_id    uuid NOT NULL REFERENCES fx.revaluation (id),
        ledger_account_id integer NOT NULL REFERENCES ledger.account (id),
        currency          char(3) NOT NULL REFERENCES fx.currency (code),
        foreign_balance   numeric(20, 4) NOT NULL,
        rate              numeric(24, 12) NOT NULL,
        rate_id           uuid NOT NULL REFERENCES fx.rate (id),
        carrying          numeric(20, 4) NOT NULL,
        restated          numeric(20, 4) NOT NULL,
        difference        numeric(20, 4) NOT NULL,
        transaction_id    integer REFERENCES ledger.transaction (id),
        PRIMARY KEY (revaluation_id, ledger_account_id)
    );
    COMMENT ON TABLE fx.revaluation IS
        'Each restatement of an entity''s foreign-currency monetary accounts at the closing '
        'rate, with the journal entry that posts the gain or loss.';
    CREATE TRIGGER revaluation_append_only BEFORE UPDATE OR DELETE ON fx.revaluation
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();
    CREATE TRIGGER revaluation_line_append_only BEFORE UPDATE OR DELETE ON fx.revaluation_line
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();

    CREATE TABLE fx.equity_history (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id         uuid NOT NULL REFERENCES entity.entity (id),
        -- NULL is retained earnings of prior fiscal years.
        ledger_account_id integer REFERENCES ledger.account (id),
        as_of             date NOT NULL,
        functional_amount numeric(20, 4) NOT NULL,
        reporting_amount  numeric(20, 4) NOT NULL,
        recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by       text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE fx.equity_history IS
        'An equity balance in the functional currency and its reporting-currency amount at '
        'historical rates, for translation. The latest on or before a date stands.';
    CREATE TRIGGER equity_history_append_only BEFORE UPDATE OR DELETE ON fx.equity_history
        FOR EACH ROW EXECUTE FUNCTION locale.append_only();

    GRANT SELECT ON ALL TABLES IN SCHEMA fx TO upp_app, upp_ledger_writer;
    GRANT INSERT ON fx.rate TO upp_app;
    GRANT INSERT ON fx.entity_currency, fx.rate, fx.account_currency, fx.posting,
        fx.revaluation, fx.revaluation_line, fx.equity_history TO upp_ledger_writer;
    GRANT UPDATE ON fx.entity_currency TO upp_ledger_writer;
    GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA fx, locale TO upp_app, upp_ledger_writer;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
