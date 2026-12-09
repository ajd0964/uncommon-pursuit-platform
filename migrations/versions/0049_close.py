"""Month-end and year-end close (decision 0054).

Ara, 2026-12-09: "accounting has to have a formal monthly and year end close procedure,
finalized by human, tasks delegated to AI agents that complete specialized reconciliation
and month end / year end close tasks."

- `close.period`: one row per entity and month: open, soft closed (only close adjustments
  post) or locked (nothing posts). Changed only through the functions below, each of which
  names a person and a reason; `close.period_event` keeps every change, append-only.
- A guard on every ledger row (`ledger_close_guard`) refuses a posting into a locked month,
  and into a soft-closed month unless the posting is a close adjustment. It sits beside the
  library's own reporting-period guard (decision 0002), on the same table, so no posting
  path can step around it.
- `close.run`: one close of one entity for one month or one fiscal year. `close.task`: its
  tasks, from the written procedure (upp.close.procedure). An agent prepares a task and
  leaves a `close.workpaper` (append-only, SHA-256 digested); a person signs it off. The
  reviewer is always a person and never the preparer, held here, not on the screen.
- `close.certify`: a person certifies a run once every task is signed off or marked not
  applicable with a reason. Certifying a month locks it; certifying a year (every month
  locked) closes the fiscal year in the ledger (library reporting period CLOSED). The
  certification keeps the package digest and the head of the ledger chain at that moment
  (`close.certification`, append-only), so a later change to the books is detectable.
- `close.reopen_month` / `close.reopen_year`: a person, with a reason. A reopened month is
  soft closed (adjustments only) and its agent tasks go back to be prepared again; a
  reopened year takes journal entries only (library ADJUSTING) and December soft closes.
- `close.adjustment`: every close adjustment, with the person who posted it.
- `close.flux_note`: the explanation of each variance the flux agent flags.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-09
"""

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A new value of an enum can be added in a migration but not used in the same one; the
    # guard below compares text, so nothing here uses it.
    op.execute("ALTER TYPE ledger.subledger ADD VALUE IF NOT EXISTS 'close_adjustment'")
    op.execute(
        r"""
    CREATE SCHEMA close;
    GRANT USAGE ON SCHEMA close TO upp_app, upp_ledger_writer;

    CREATE FUNCTION close.is_person(p uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM identity.party WHERE id = p AND kind = 'person')
    $$;

    CREATE FUNCTION close.refuse_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END $$;

    -- Periods ----------------------------------------------------------------------------

    CREATE TABLE close.period (
        entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        month       date NOT NULL CHECK (month = date_trunc('month', month)::date),
        state       text NOT NULL CHECK (state IN ('open', 'soft_closed', 'locked')),
        changed_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (entity_id, month)
    );
    COMMENT ON TABLE close.period IS
        'Each entity''s months: open, soft closed (close adjustments only) or locked. No row '
        'means open. Changed only by the close functions, each naming a person and a reason.';

    CREATE TABLE close.period_event (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        month       date NOT NULL,
        from_state  text NOT NULL,
        to_state    text NOT NULL,
        by_party    uuid NOT NULL REFERENCES identity.party (id),
        reason      text NOT NULL CHECK (btrim(reason) <> ''),
        run_id      uuid,
        at          timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TRIGGER period_event_append_only BEFORE UPDATE OR DELETE ON close.period_event
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    CREATE FUNCTION close.month_state(p_entity uuid, p_month date) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce((SELECT state FROM close.period
                          WHERE entity_id = p_entity
                            AND month = date_trunc('month', p_month)::date), 'open')
    $$;

    -- The one writer of close.period.
    CREATE FUNCTION close._move(p_entity uuid, p_month date, p_to text, p_party uuid,
                                p_reason text, p_run uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        m date := date_trunc('month', p_month)::date;
        cur text;
    BEGIN
        IF NOT close.is_person(p_party) THEN
            RAISE EXCEPTION 'a period changes only by a person''s act'
                USING ERRCODE = 'check_violation';
        END IF;
        IF btrim(coalesce(p_reason, '')) = '' THEN
            RAISE EXCEPTION 'a period change needs its reason' USING ERRCODE = 'check_violation';
        END IF;
        PERFORM pg_advisory_xact_lock(hashtext('upp.close.' || p_entity::text || m::text));
        cur := close.month_state(p_entity, m);
        INSERT INTO close.period_event (entity_id, month, from_state, to_state, by_party,
                                        reason, run_id)
        VALUES (p_entity, m, cur, p_to, p_party, btrim(p_reason), p_run);
        INSERT INTO close.period (entity_id, month, state) VALUES (p_entity, m, p_to)
            ON CONFLICT (entity_id, month)
            DO UPDATE SET state = EXCLUDED.state, changed_at = clock_timestamp();
    END $$;

    CREATE FUNCTION close.soft_close(p_entity uuid, p_month date, p_party uuid,
                                     p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF close.month_state(p_entity, p_month) <> 'open' THEN
            RAISE EXCEPTION 'only an open month is soft closed' USING ERRCODE = 'check_violation';
        END IF;
        PERFORM close._move(p_entity, p_month, 'soft_closed', p_party, p_reason, NULL);
    END $$;

    CREATE FUNCTION close.unsoft_close(p_entity uuid, p_month date, p_party uuid,
                                       p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF close.month_state(p_entity, p_month) <> 'soft_closed' THEN
            RAISE EXCEPTION 'only a soft-closed month is opened again'
                USING ERRCODE = 'check_violation';
        END IF;
        PERFORM close._move(p_entity, p_month, 'open', p_party, p_reason, NULL);
    END $$;

    -- The posting guard -------------------------------------------------------------------

    CREATE FUNCTION close.guard_posting() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        ent uuid;
        st  text;
        sub text;
    BEGIN
        SELECT b.entity_id INTO ent FROM ledger.entity_book b
         WHERE b.ledger_entity_id = NEW.entity_id;
        IF ent IS NULL THEN
            RETURN NEW;
        END IF;
        st := close.month_state(ent, NEW.transaction_date::date);
        IF st = 'open' THEN
            RETURN NEW;
        END IF;
        IF st = 'locked' THEN
            RAISE EXCEPTION 'the books for % are locked: nothing posts to a locked month',
                to_char(NEW.transaction_date, 'FMMonth YYYY')
                USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT c.subledger::text INTO sub FROM ledger.posting_context c
         WHERE c.transaction_id = NEW.transaction_id;
        IF sub IS DISTINCT FROM 'close_adjustment' THEN
            RAISE EXCEPTION '% is soft closed: only close adjustments post to it',
                to_char(NEW.transaction_date, 'FMMonth YYYY')
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER ledger_close_guard
        BEFORE INSERT ON ledger.ledger
        FOR EACH ROW EXECUTE FUNCTION close.guard_posting();

    -- Runs, tasks and workpapers ------------------------------------------------------------

    CREATE TABLE close.run (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id     uuid NOT NULL REFERENCES entity.entity (id),
        kind          text NOT NULL CHECK (kind IN ('month', 'year')),
        month         date NOT NULL CHECK (month = date_trunc('month', month)::date),
        state         text NOT NULL DEFAULT 'in_progress'
                      CHECK (state IN ('in_progress', 'certified')),
        procedure_version text NOT NULL,
        opened_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        opened_by     text DEFAULT governance.current_actor(),
        UNIQUE (entity_id, kind, month)
    );
    COMMENT ON COLUMN close.run.month IS
        'The month closed; for a year, the first month of the fiscal year.';

    CREATE TABLE close.task (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        run_id            uuid NOT NULL REFERENCES close.run (id),
        code              text NOT NULL,
        seq               integer NOT NULL,
        phase             text NOT NULL,
        title             text NOT NULL,
        agent             text,
        due_on            date NOT NULL,
        state             text NOT NULL DEFAULT 'open' CHECK (state IN (
                              'open', 'prepared', 'returned', 'signed_off', 'not_applicable')),
        prepared_by_agent text,
        prepared_by_party uuid REFERENCES identity.party (id),
        prepared_at       timestamptz,
        workpaper_id      uuid,
        reviewed_by_party uuid REFERENCES identity.party (id),
        reviewed_at       timestamptz,
        review_note       text,
        UNIQUE (run_id, code),
        CHECK (prepared_by_agent IS NULL OR prepared_by_party IS NULL),
        -- The reviewer is a person (checked by trigger) and never the one who prepared it.
        CHECK (reviewed_by_party IS NULL OR reviewed_by_party IS DISTINCT FROM prepared_by_party),
        CHECK (state NOT IN ('signed_off', 'not_applicable')
               OR (reviewed_by_party IS NOT NULL AND reviewed_at IS NOT NULL)),
        -- An agent's task is signed off only once something was prepared.
        CHECK (state <> 'signed_off' OR agent IS NULL OR workpaper_id IS NOT NULL),
        CHECK (state <> 'not_applicable' OR btrim(coalesce(review_note, '')) <> ''),
        CHECK (state <> 'returned' OR btrim(coalesce(review_note, '')) <> '')
    );

    CREATE FUNCTION close.check_task() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.reviewed_by_party IS NOT NULL AND NOT close.is_person(NEW.reviewed_by_party) THEN
            RAISE EXCEPTION 'a task is signed off by a person' USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP = 'UPDATE' AND (SELECT state FROM close.run WHERE id = NEW.run_id) = 'certified'
           AND current_setting('upp.close_reopening', true) IS DISTINCT FROM 'on' THEN
            RAISE EXCEPTION 'the close is certified: reopen the period to change a task'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER task_check BEFORE INSERT OR UPDATE ON close.task
        FOR EACH ROW EXECUTE FUNCTION close.check_task();

    CREATE TABLE close.workpaper (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        task_id           uuid NOT NULL REFERENCES close.task (id),
        prepared_by_agent text,
        agent_version     text,
        prepared_by_party uuid REFERENCES identity.party (id),
        summary           text NOT NULL,
        figures           jsonb NOT NULL DEFAULT '{}',
        exceptions        jsonb NOT NULL DEFAULT '[]',
        difference        numeric(14, 2),
        ties              boolean NOT NULL,
        digest            text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
        created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK ((prepared_by_agent IS NULL) <> (prepared_by_party IS NULL))
    );
    CREATE TRIGGER workpaper_append_only BEFORE UPDATE OR DELETE ON close.workpaper
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();
    ALTER TABLE close.task ADD CONSTRAINT task_workpaper_fk
        FOREIGN KEY (workpaper_id) REFERENCES close.workpaper (id);

    CREATE TABLE close.flux_note (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        task_id      uuid NOT NULL REFERENCES close.task (id),
        account_id   integer NOT NULL,
        explanation  text NOT NULL CHECK (length(btrim(explanation)) >= 10),
        by_party     uuid NOT NULL REFERENCES identity.party (id),
        ai_action_id uuid,
        at           timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    COMMENT ON TABLE close.flux_note IS
        'The explanation of a flagged variance (D06 §06: every variance is explained), by a '
        'person; where an AI draft was used, its action is named. Latest per account counts.';
    CREATE TRIGGER flux_note_append_only BEFORE UPDATE OR DELETE ON close.flux_note
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    CREATE TABLE close.adjustment (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id       uuid NOT NULL REFERENCES entity.entity (id),
        month           date NOT NULL,
        transaction_id  integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        narration       text NOT NULL,
        posted_by_party uuid NOT NULL REFERENCES identity.party (id),
        at              timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TRIGGER adjustment_append_only BEFORE UPDATE OR DELETE ON close.adjustment
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    -- Certification and reopening -----------------------------------------------------------

    CREATE TABLE close.certification (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        run_id         uuid NOT NULL REFERENCES close.run (id),
        act            text NOT NULL CHECK (act IN ('certified', 'reopened')),
        by_party       uuid NOT NULL REFERENCES identity.party (id),
        note           text NOT NULL CHECK (btrim(note) <> ''),
        package_digest text CHECK (package_digest IS NULL OR package_digest ~ '^[0-9a-f]{64}$'),
        package_document uuid,
        chain_seq      bigint,
        chain_digest   text,
        at             timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (act <> 'certified' OR package_digest IS NOT NULL)
    );
    CREATE TRIGGER certification_append_only BEFORE UPDATE OR DELETE ON close.certification
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    CREATE FUNCTION close.fiscal_year_months(p_first date) RETURNS SETOF date
    LANGUAGE sql IMMUTABLE AS $$
        SELECT (p_first + make_interval(months => n))::date FROM generate_series(0, 11) n
    $$;

    CREATE FUNCTION close.certify(p_run uuid, p_party uuid, p_note text, p_digest text,
                                  p_document uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        r close.run;
        waiting integer;
        unlocked integer;
        lent integer;
        seq bigint;
        dig text;
    BEGIN
        SELECT * INTO r FROM close.run WHERE id = p_run FOR UPDATE;
        IF r.id IS NULL THEN
            RAISE EXCEPTION 'no such close' USING ERRCODE = 'no_data_found';
        END IF;
        IF r.state = 'certified' THEN
            RAISE EXCEPTION 'this close is already certified' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT close.is_person(p_party) THEN
            RAISE EXCEPTION 'a close is certified by a person' USING ERRCODE = 'check_violation';
        END IF;
        IF btrim(coalesce(p_note, '')) = '' THEN
            RAISE EXCEPTION 'a certification carries its note' USING ERRCODE = 'check_violation';
        END IF;
        SELECT count(*) INTO waiting FROM close.task
         WHERE run_id = p_run AND state NOT IN ('signed_off', 'not_applicable');
        IF waiting > 0 THEN
            RAISE EXCEPTION '% task(s) are not signed off', waiting
                USING ERRCODE = 'check_violation';
        END IF;
        IF r.kind = 'month' THEN
            IF close.month_state(r.entity_id, r.month) <> 'soft_closed' THEN
                RAISE EXCEPTION 'soft close the month before it is certified'
                    USING ERRCODE = 'check_violation';
            END IF;
            PERFORM close._move(r.entity_id, r.month, 'locked', p_party,
                                'Certified: ' || btrim(p_note), p_run);
        ELSE
            SELECT count(*) INTO unlocked FROM close.fiscal_year_months(r.month) m
             WHERE close.month_state(r.entity_id, m) <> 'locked';
            IF unlocked > 0 THEN
                RAISE EXCEPTION '% month(s) of the fiscal year are not locked', unlocked
                    USING ERRCODE = 'check_violation';
            END IF;
            SELECT ledger_entity_id INTO lent FROM ledger.entity_book WHERE entity_id = r.entity_id;
            UPDATE ledger.reporting_period SET status = 'CLOSED'
             WHERE entity_id = lent AND calendar_year = extract(year FROM r.month)::integer;
        END IF;
        SELECT c.seq, c.digest INTO seq, dig FROM ledger.chain c ORDER BY c.seq DESC LIMIT 1;
        INSERT INTO close.certification (run_id, act, by_party, note, package_digest,
                                         package_document, chain_seq, chain_digest)
        VALUES (p_run, 'certified', p_party, btrim(p_note), p_digest, p_document, seq, dig);
        UPDATE close.run SET state = 'certified' WHERE id = p_run;
    END $$;

    CREATE FUNCTION close._reopen_run(p_run uuid, p_party uuid, p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF p_run IS NULL THEN
            RETURN;
        END IF;
        PERFORM set_config('upp.close_reopening', 'on', true);
        INSERT INTO close.certification (run_id, act, by_party, note)
        VALUES (p_run, 'reopened', p_party, btrim(p_reason));
        UPDATE close.run SET state = 'in_progress' WHERE id = p_run;
        -- Every agent task is prepared again against the books as they now stand.
        UPDATE close.task SET state = 'open', prepared_by_agent = NULL, prepared_by_party = NULL,
               prepared_at = NULL, workpaper_id = NULL, reviewed_by_party = NULL,
               reviewed_at = NULL, review_note = NULL
         WHERE run_id = p_run AND agent IS NOT NULL;
        PERFORM set_config('upp.close_reopening', 'off', true);
    END $$;

    CREATE FUNCTION close.reopen_month(p_entity uuid, p_month date, p_party uuid,
                                       p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        m date := date_trunc('month', p_month)::date;
        lent integer;
        yr_state ledger.status;
    BEGIN
        IF close.month_state(p_entity, m) <> 'locked' THEN
            RAISE EXCEPTION 'only a locked month is reopened' USING ERRCODE = 'check_violation';
        END IF;
        SELECT ledger_entity_id INTO lent FROM ledger.entity_book WHERE entity_id = p_entity;
        SELECT rp.status INTO yr_state FROM ledger.reporting_period rp
         WHERE rp.entity_id = lent AND rp.calendar_year = (
             SELECT extract(year FROM m)::integer
                    - CASE WHEN extract(month FROM m) >= coalesce(e.year_start, 1) THEN 0 ELSE 1 END
               FROM ledger.entity e WHERE e.id = lent);
        IF yr_state = 'CLOSED' THEN
            RAISE EXCEPTION 'the fiscal year is closed: the Principal reopens the year first'
                USING ERRCODE = 'check_violation';
        END IF;
        PERFORM close._move(p_entity, m, 'soft_closed', p_party, 'Reopened: ' || p_reason,
            (SELECT id FROM close.run WHERE entity_id = p_entity AND kind = 'month' AND month = m));
        PERFORM close._reopen_run(
            (SELECT id FROM close.run WHERE entity_id = p_entity AND kind = 'month' AND month = m),
            p_party, p_reason);
    END $$;

    CREATE FUNCTION close.reopen_year(p_run uuid, p_party uuid, p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        r close.run;
        lent integer;
        last date;
    BEGIN
        SELECT * INTO r FROM close.run WHERE id = p_run AND kind = 'year' FOR UPDATE;
        IF r.state IS DISTINCT FROM 'certified' THEN
            RAISE EXCEPTION 'only a certified year is reopened' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT close.is_person(p_party) OR btrim(coalesce(p_reason, '')) = '' THEN
            RAISE EXCEPTION 'a person reopens a year, with the reason'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT ledger_entity_id INTO lent FROM ledger.entity_book WHERE entity_id = r.entity_id;
        UPDATE ledger.reporting_period SET status = 'ADJUSTING'
         WHERE entity_id = lent AND calendar_year = extract(year FROM r.month)::integer;
        PERFORM close._reopen_run(p_run, p_party, p_reason);
        last := (r.month + interval '11 months')::date;
        PERFORM close.reopen_month(r.entity_id, last, p_party, 'Year reopened: ' || p_reason);
    END $$;

    -- Access ---------------------------------------------------------------------------------

    GRANT SELECT ON close.period, close.period_event, close.run, close.task, close.workpaper,
        close.flux_note, close.adjustment, close.certification TO upp_app, upp_ledger_writer;
    GRANT INSERT, UPDATE ON close.run, close.task TO upp_ledger_writer;
    GRANT INSERT ON close.workpaper, close.flux_note, close.adjustment TO upp_ledger_writer;
    GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA close TO upp_app, upp_ledger_writer;

    ALTER TABLE close.period ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.period_event ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.run ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.adjustment ENABLE ROW LEVEL SECURITY;
    CREATE POLICY period_team ON close.period FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY period_event_team ON close.period_event FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY run_team ON close.run FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY adjustment_team ON close.adjustment FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    -- Tasks, workpapers, notes and certifications are seen through their run's entity.
    CREATE FUNCTION close.run_in_scope(p_run uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM close.run r WHERE r.id = p_run
                          AND r.entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
    $$;
    CREATE FUNCTION close.task_in_scope(p_task uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT close.run_in_scope((SELECT run_id FROM close.task WHERE id = p_task))
    $$;
    GRANT EXECUTE ON FUNCTION close.run_in_scope(uuid), close.task_in_scope(uuid) TO upp_app;
    ALTER TABLE close.task ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.workpaper ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.flux_note ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.certification ENABLE ROW LEVEL SECURITY;
    CREATE POLICY task_team ON close.task FOR SELECT TO upp_app
        USING (close.run_in_scope(run_id));
    CREATE POLICY certification_team ON close.certification FOR SELECT TO upp_app
        USING (close.run_in_scope(run_id));
    CREATE POLICY workpaper_team ON close.workpaper FOR SELECT TO upp_app
        USING (close.task_in_scope(task_id));
    CREATE POLICY flux_note_team ON close.flux_note FOR SELECT TO upp_app
        USING (close.task_in_scope(task_id));
    CREATE POLICY task_writer ON close.task TO upp_ledger_writer USING (true) WITH CHECK (true);
    CREATE POLICY certification_writer ON close.certification TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY workpaper_writer ON close.workpaper TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY flux_note_writer ON close.flux_note TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY period_writer ON close.period TO upp_ledger_writer USING (true) WITH CHECK (true);
    CREATE POLICY period_event_writer ON close.period_event TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY run_writer ON close.run TO upp_ledger_writer USING (true) WITH CHECK (true);
    CREATE POLICY adjustment_writer ON close.adjustment TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
