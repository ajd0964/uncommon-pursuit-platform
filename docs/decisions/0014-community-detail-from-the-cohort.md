# 0014. Detail screens designed from the cohort, then past it (MVP+)

Date: 2026-12-07. Status: proposed for the Kingsbrook MVP+, subject to the owner's veto.

## Why

The owner reviewed the first detail screens (decision 0012) and wrote: "you should be using
the cohort to design the detail screens. there are no detail about the community on the
screen". The community page showed occupancy and the books but nothing about the place
itself. This decision sets each detail screen from what the best of the cohort shows, then
adds what no one in the cohort shows. Every field traces to a cohort finding or a canon
standard. Public sources only. Rent Manager is Kingsbrook's legacy data source and is not a
benchmark (owner, 2026-12-06).

## Cohort trace

Read 2026-12-07 from public vendor pages. "Confirmed" means the page states it; "inferred"
means we read it from screenshots or wording that implies it.

| Field or section | Who in the cohort shows it | Status | How this platform goes past it |
|---|---|---|---|
| Occupancy, physical | Entrata (KPI blog), Yardi Breeze (dashboard), ManageAmerica | Confirmed | Shown with charges each month and per home site in one band, every figure opens its record |
| Sites apart from homes; community-owned vs resident-owned homes | Yardi Breeze MH features; ManageAmerica | Confirmed | Counted on the community and shown on every home site record with the date the household arrived |
| Site map | Yardi Breeze MH (community site maps as documents); ManageAmerica interactive mapping | Confirmed | A live map of all 233 home sites from the ledger: occupied, owes, open; each tile opens the site. The surveyed plat replaces the grid once positions are on file |
| Open balance by household, aging 30/60/90 | Entrata, Yardi Breeze, AppFolio | Confirmed | One open balance figure everywhere, tied to ledger receivables with the equation shown. Aging begins with platform billing; until then grouped by size (held ruling, 0012) |
| NOI, income lines, cash, deposits held | Entrata (P&L/NOI reports); Buildium (deposit as a liability) | Confirmed | Year to date from the journal, not a report extract; trends begin after the first month-end close |
| Tenure | none found | Gap | Average and longest tenure with a distribution; residents who stay are the business |
| Service answered on time | Entrata (work order progress) | Confirmed (counts only) | Measured against the D02 §06 clocks, not counted: cohort gap "service measured as operations" (PM memo v05) |
| Utilities and how each is billed | ManageAmerica (utility billing); Yardi Breeze (add-on) | Confirmed | On the profile per service, the first step of the utility recovery gap (PM memo v05) |
| Amenities, year opened, acreage, age-qualified, office, website | Yardi Breeze and ManageAmerica marketing listings | Inferred | Editable by the team on one screen; anything unknown shows as not on file, never guessed |
| Ownership and entity | none found on a property screen | Gap | Owner entity and percentage from the entity register on the community itself, for lender-ready reporting (PM memo v05 owner gap) |
| The team | none found on a property screen | Gap | Team members scoped to the community, from identity |
| Documents per community and per household | ManageAmerica; Yardi Breeze MH | Confirmed | Filed under the retention class (D17), each with its SHA-256 |
| Household ledger with running balance, deposit apart | Buildium; AppFolio tenant ledger | Confirmed | Opening balance carried over is named, deposit held shown apart, statement one tap from the household |
| Choose a room from a map | Hilton (hospitality memo v01) | Confirmed | Borrowed for the site map |

Sources (public, read or matched 2026-12-07):
[Yardi Breeze MH](https://www.yardibreeze.com/mh),
[Yardi Breeze MH features](https://www.yardibreeze.com/manufactured-housing-features/),
[Yardi Breeze MH brochure](https://resources.yardi.com/documents/yardi-breeze-manufactured-housing-brochure),
[ManageAmerica community tracking](https://www.manageamerica.com/solutions/community-tracking),
[ManageAmerica mapping](https://www.manageamerica.com/interactive-property-management-mapping-system),
[Entrata, renewal, financial and maintenance reports](https://www.entrata.com/blog/how-renewal-financial-and-maintenance-reports-keep-noi-strong),
[Buildium lease ledger](https://www.buildium.com/dictionary/lease-ledger/),
and the project research `PMSoftwareFindingsMemo_2026-12-04_v05.md` and
`HospitalitySoftwareFindingsMemo_2026-12-04_v01.md`.

## What changed

- Migration 0016 adds to `inventory.property_profile`: year opened, acreage, age-qualified,
  office phone, website (https only), description, amenities, and water, sewer, electric,
  gas and trash as `inventory.utility_service`.
- `/team/community` is rebuilt: header with Edit details; a noir band; five figures; the site
  map; home sites and homes; tenure and the largest open balances; the financial summary;
  and an aside with About, Location (Apple Maps link), Ownership, Utilities, Amenities, the
  team and Documents.
- `/team/community/edit` lets a team member set the profile. Blank stays blank.
- The household overview gains a facts card (home site, moved in and tenure, each month,
  deposit held); the home site gains Home ownership, Since, and a Rules and compliance card.
- Every section with no data shows a designed empty state saying what is missing and why.

## Rulings held for the owner's veto

- The site map is a grid in site order until surveyed positions exist; no invented layout.
- The street address shows "not carried over from Rent Manager" on Kingsbrook until a team
  member enters it; the importer does not pull contact or address data off the Mac.
- Rules and compliance (violations) is a designed placeholder; the domain is not built.
