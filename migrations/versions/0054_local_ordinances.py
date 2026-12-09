"""Local fair housing ordinances for the five properties (decision 0059).

Researched from public sources on 2026-12-09, on Ara's direction to research now and have
counsel confirm afterward (decision 0056). Properties and municipalities as Ara gave them
(2026-12-09): Kingsbrook Estates, Almont; Keego Harbor, Keego Harbor; Twin Pines, Albion;
Tallmadge Meadows, Tallmadge; Crystal Downs, Whitehall Township.

- `fairhousing.place_review`: that a place was searched, when, what was found and where we
  looked. A place searched with no ordinance found is recorded as such, so the registry says
  "none found as of" instead of "not yet researched". Counsel's review is pending on each.
- The City of Albion's non-discrimination ordinance adds education, height and weight in
  housing. Its text was not read: the classes come from a city contract clause that applies
  them "pursuant to City Ordinance" (Council packet, 5 October 2020, p. 37). Inferred until
  counsel or the ordinance text confirms it.
"""

from __future__ import annotations

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

ALBION = "US-MI/City of Albion"
PACKET = "https://cms1files.revize.com/albion/document_center/10-5-2020%20Council%20Packet.pdf"


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE fairhousing.place_review (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        place           text NOT NULL CHECK (place ~ '^US-[A-Z]{2}/.+$'),
        reviewed_on     date NOT NULL,
        result          text NOT NULL CHECK (result IN ('none_found', 'classes_added')),
        searched        text NOT NULL CHECK (btrim(searched) <> ''),
        note            text,
        counsel_review  text NOT NULL DEFAULT 'pending'
                            CHECK (counsel_review IN ('pending', 'reviewed')),
        recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by     text DEFAULT governance.current_actor()
    );
    CREATE INDEX place_review_place ON fairhousing.place_review (place, reviewed_on DESC);
    COMMENT ON TABLE fairhousing.place_review IS
        'Each search of a place for local fair housing law: when, the result and where we '
        'looked. The latest review stands; earlier ones are kept.';
    CREATE TRIGGER place_review_audit AFTER INSERT OR UPDATE ON fairhousing.place_review
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT ON fairhousing.place_review TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON fairhousing.place_review TO upp_ledger_writer;
    """
    )
    op.execute(
        f"""
    INSERT INTO fairhousing.protected_class (place, level, protected_class, applies_when,
        source_citation, source_url, verified_on, confidence, effective)
    SELECT '{ALBION}', 'municipal', c, 'Within the City of Albion only',
           'City of Albion Non-Discrimination Ordinance (Ord. 2015-04), classes as restated '
           'in a city contract clause applying them to housing "pursuant to City Ordinance"; '
           'ordinance text not read',
           '{PACKET}', '2026-12-09', 'inferred', '[2026-12-09,)'::daterange
      FROM (VALUES ('Education'), ('Height'), ('Weight')) v(c);

    INSERT INTO fairhousing.place_review (place, reviewed_on, result, searched, note) VALUES
    ('{ALBION}', '2026-12-09', 'classes_added',
     'City ordinance list (cityofalbionmi.gov); Council packet 2020-10-05; MML list of human '
     'rights ordinances (as of 2018)',
     'Adds education, height and weight; the rest of its list repeats federal and Michigan '
     'classes. Confirm the city boundary: the ordinance does not reach Albion Township.'),
    ('US-MI/Calhoun County', '2026-12-09', 'none_found',
     'County and fair housing searches; MML list (as of 2018)', NULL),
    ('US-MI/City of Keego Harbor', '2026-12-09', 'none_found',
     'Keego Harbor code (municode, city site), council records search; MML list (as of 2018)',
     NULL),
    ('US-MI/Oakland County', '2026-12-09', 'none_found',
     'Oakland County fair housing page (cites federal and state law only); MML list', NULL),
    ('US-MI/Almont Township', '2026-12-09', 'none_found',
     'Almont Township and Village of Almont ordinance listings; MML list (as of 2018)',
     'Kingsbrook Estates, 4600 N. Van Dyke Road, is taken to be in Almont Township, not the '
     'Village; confirm.'),
    ('US-MI/Lapeer County', '2026-12-09', 'none_found', 'County searches; MML list', NULL),
    ('US-MI/Tallmadge Charter Township', '2026-12-09', 'none_found',
     'Tallmadge Charter Township ordinances (tallmadge.com, ecode360); MML list',
     'Tallmadge Meadows, 11630 14th Ave NW (Grand Rapids mailing address), is taken to be in '
     'the township, outside the City of Grand Rapids, whose human rights ordinance would '
     'otherwise apply; confirm.'),
    ('US-MI/Ottawa County', '2026-12-09', 'none_found', 'County searches; MML list', NULL),
    ('US-MI/Whitehall Township', '2026-12-09', 'none_found',
     'Whitehall Township general and zoning ordinances (whitehalltwp.org); Muskegon 2023 '
     'Analysis of Impediments; MML list', NULL),
    ('US-MI/Muskegon County', '2026-12-09', 'none_found',
     'Muskegon 2015 and 2023 Analyses of Impediments; MML list', NULL);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
