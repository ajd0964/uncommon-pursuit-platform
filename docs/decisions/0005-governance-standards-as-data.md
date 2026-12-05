# 0005. Canon standards as data; retention, audit, documents and legal holds

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

## Standards as data

Every canon-set target the platform enforces is a row in `governance.standard`, carrying the
canon document, version, section and the canon's own words. The service clock engine, the
gesture log and the data-rights workflow read their targets from there; none is a constant
in code. A change to the canon is made by closing the row's effective range and adding a new
row, so the target in force on any past date can be shown with the line that set it.

Seeded on 2026-12-05 from the governing editions at `00_Canon/Artifacts`:

- D02 v157 §06: the nine Response Time Standards (emergency on-site within 60 minutes and
  resolved the same day; routine acknowledged under 4 hours and 90% resolved within 24
  hours; and the rest of the table), and the Authority Principle guidelines ($100, $250,
  $500, $1,000) with the five-minute and fifteen-minute absence rules.
- D02 v157 §08, §18, §22: post-crisis check-in within 48 hours; suspected data breach
  reported within 2 hours; written incident report within 24 hours; threatening
  interaction notice within 2 hours; damage claim above GM authority within 24 hours.
- D24 v15 §07 and §08: access summary within 30 days; correction within 7 days;
  operational dossier inactive within 90 days of departure; seven-year alumni bound.
- D17 v94 §14: the fifteen rows of the Record Retention Schedule, as `retention_class`.

**Guidelines are not gates.** D02 §06 states that a per-incident guideline "is a
documentation trigger, not an authorization gate." The platform therefore never blocks a
gesture for exceeding a guideline; the service slice requires the daily-log entry instead.

## Jurisdiction rules

`governance.jurisdiction_rule` holds local law by jurisdiction and topic, each row with its
public source, the date verified, whether the value is confirmed from the source or
inferred, and counsel's review state. It is empty in this change; Michigan rows arrive with
the slice that first uses them (security deposits), each researched and cited then.

## Audit

`governance.audit_event` is partitioned by month and append-only. Row triggers on the
tables that hold people and places record the action, the record, the actor, the signed-in
person, the reason and **which columns changed, never their values**, so the trail holds
no personal data of its own. Reads of the dossier through the doors go through
`identity.read_dossier(party, purpose)`, which refuses a read with no purpose and logs it.

## Documents and holds

`governance.document` files every document under the shortcode its entity carried at
filing, as the storage-key prefix (`KE/lease_agreement/<id>`), and keeps it if the shortcode
later changes. Documents are never deleted (D17 §14). A status change (inactive, erased)
must be accompanied in the same transaction by a `record_status_change` row naming its
approval. Erasure is refused while any open legal hold covers the document directly, its
entity, a linked record or a linked person; dossier entries of a person under hold cannot
be deleted (D24 §08: neither erasure nor deletion overrides a legal hold). Holds are not
visible to the doors.

## Not yet done

The breach-notification statutory clocks: D24 §08 records that the canon carries none and
that the provision is owed by the Principal with counsel. Until it exists the platform
holds only the internal two-hour report.
