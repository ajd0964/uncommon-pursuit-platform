# 0017. The asset record (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the institutional design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The second of the five pull requests that build the approved institutional design (decision
0016). The community screen read as a profile page: figures without a basis, no operating
statement, no aging and no record of who changed what. The audit (design file
InstitutionalGradeAudit_2026-12-07_v01) names these as findings 2, 3, 4 and 6. This change
rebuilds `/team/community` as an asset record on the approved mockup
(MockupAssetDetail_2026-12-07_v01).

## What changes

- **Header and tabs.** A breadcrumb from the portfolio, the asset's name and shortcode, its
  class, address, home sites, age qualification, owner and team on one line. Tabs lead to
  home sites, households, open balance, service, books, documents and activity, each with
  its count.
- **Eight figures with their basis**: occupied sites, occupancy, average monthly charge per
  occupied site, income year to date, NOI year to date, open balance (with its share of
  monthly charges), deposits held, and service on time against the D02 §06 clock.
- **Operating statement**, year to date, by account from the journal, with per-site and
  share-of-income columns, totals and NOI. Export as CSV filed under the asset's shortcode
  (`<SHORTCODE>_OperatingStatement<year>_<date>_v01.csv`), the platform's filing rule.
- **Rent roll by site type**: sites, occupied, occupancy, average and total monthly charges,
  with a totals row that is the sum of the rows.
- **Open balance by age**, by days past due, with a stacked bar on the validated aging ramp.
  The buckets sum to the open balance.
- **Asset particulars, utilities, amenities and team**, as dense key-value cards; the home
  site map at higher density; the documents filed under the shortcode.
- **Activity**: every recorded change to the asset's leases, service requests, documents and
  particulars, naming who made it and the reason given, in the asset's time zone, with the
  journal's postings beside them.
- **Migration 0017** adds `governance.property_activity(property, limit)`. The audit trail has
  no property column, so row-level security cannot scope it, and the application role cannot
  read it. The function is the console's only door to it: it answers only for an asset in
  the caller's `governance.team_entities()`, the same test the row-level policies apply, and
  only for records belonging to that asset.

## Traces

| Feature | Trace |
|---|---|
| Figures with basis and not-yet-meaningful states | Audit findings 2 and 9 |
| Operating statement, rent roll, aging, dense cards | Audit findings 3 and 4 |
| Statement export under the shortcode | Audit finding 5; platform filing rule (owner, 2026-12-04) |
| Activity with actor and reason | Audit finding 6; ADR 0004 actor and change reason |
| Service on time | D02 §06 response clock (ADR 0008) |

## Rulings held for the owner's veto

1. **Aging allocates newest charges first.** A household's balance is matched to its newest
   open charges, so the oldest charge is the one still owed. Any part of a balance that no
   open charge explains, such as an opening balance carried in at the November 30
   conversion, is shown on its own line ("carried in at conversion, age not on file") and is
   never guessed into a bucket. In the demonstration every balance is carried, because no
   rent run has posted yet.
2. **Debt, valuation and acquisition basis are left off** until capital records exist on the
   platform, with a line saying so. Budget, variance and prior-year columns follow decision
   0016 ruling 4.
3. **Activity omits rows without an actor** (bulk conversion loads); the journal's postings
   summarise those instead. Changes by a resident show the resident's name.

## Not in this change

Household and general ledger (PR 3), open balance and service (PR 4), reports (PR 5);
occupancy trend charts, which wait for three month ends (decision 0016 ruling 2).
