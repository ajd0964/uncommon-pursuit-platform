# 0006. The agreement domain, built first for the lot lease

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

One `agreement.agreement` row holds every right to occupy, serve or invest, by type
(core data model v05, Domain 4). Phase 1 builds the lot lease end to end; the other types
share the tables and arrive with their phases.

**Terms are versions.** Every signing, renewal and amendment is a new `term_version`; a
signed version cannot change. A rate change closes its `charge_schedule` line and opens a
new one, and each line names the ledger account it posts to, so the rent run (next slice)
reads what to bill and where from the agreement alone.

**The calendar holds the lot.** Creating a lease places a claim on the one availability
calendar; the Phase 0 exclusion constraint refuses a second lease of the same lot for any
overlapping day. Move-out ends the claim at the start of move-out day in the property's
time zone, so the lot is free that day.

**Signatures.** An agreement becomes active only when every lessee in force at the start of
its current version has signed it. Each signature records the method, the time, the
SHA-256 digest of the exact filed document signed (refused if it does not match), and for an
electronic signature the signer's own consent to electronic records. This is the evidence
an electronic signature needs to be attributable and tied to an unaltered record. **Whether
it satisfies the federal and Michigan electronic-signature statutes has not been reviewed by
counsel**; that review is needed before the first resident signs on the platform.

**Departures.** Notice and move-out carry the departure type D05 v73 §03 names (voluntary,
non-renewal for conduct, non-renewal for repositioning, lease enforcement, transfer, death),
so the departure choreography and the deposit statement can follow the type. Notice
returns when the move-out guide is owed (24 hours, D05 v73 §04, a governance standard).

**Renewals** open with outreach and decision dates computed from the D02 v157 §06 standard
(90 days and 60 days before expiry).

**Access.** A team sees its properties' agreements; a person on an agreement sees that
agreement and its charges. A signer records their own signature; a team may record only a
wet-ink signature it witnessed.
