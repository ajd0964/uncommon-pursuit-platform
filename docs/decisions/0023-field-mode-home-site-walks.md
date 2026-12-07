# 0023. Field mode: home site walks (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the field operations design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

This is field PR 3 of 4 on the approved design (FieldOperationsAudit_2026-12-07_v01, mockup
screen 4). Before this change the platform had no record of a home site walk or inspection.
The cohort's inspection apps cover checklists with photos: Yardi Inspection Mobile, and
Quore's inspection checklists in hospitality. None of the pages read turns a finding into a
service request whose clock starts at the moment it was seen. This change does.

## What changes

- **Routes.** A walk goes route by route. A route is a street, meaning a `section` in the
  asset's space tree that holds home sites. Home sites on no street are walked in runs of
  twenty, in site-number order ("Home sites 001 to 020"). `/field/walks` lists every route
  at the asset. A walk under way is shown first, then the route walked longest ago.
- **A walk is fixed when it starts.** `service.walk` and `service.walk_site` (migration 0021)
  record the route, who started it, when, and its home sites in walking order. A second
  start of the same route resumes the walk under way; the database allows one open walk per
  route. A walk changes only once, when it is completed.
- **Six checks per home site:** home exterior, skirting, steps and deck, yard and
  landscaping, parking, utility pedestal. They live in `service.walk_check`, are created on
  first use and are editable per asset. A walk keeps the checks in force when it began.
- **OK or a note.** Each check is marked OK in one tap. "The rest OK" marks every check not
  yet marked at the home site. A note needs its words and a photo, then one tap sends it to
  the office or makes it a routine maintenance request. The request is recorded as staff
  observed, at the home site and its lease, with its clock fixed at the time of the note and
  the photo kept as its before photo. Marks in `service.walk_mark` are append-only, and the
  latest mark of a check stands.
- **Complete and dated.** When every home site has every check, the walk is complete and
  takes no more marks. The route's "last walked" date comes from it.
- **Works with no signal once opened.** The whole walk is one page, showing one home site at
  a time. "Next" opens the next home site without a trip to the server. Each mark goes
  through the phone's queue (decision 0022), so a mark sent twice is recorded once, at the
  phone's time.
- **The office's side.** Console, Operate › Home site walks (`/team/walks`) lists notes for
  the office with their photos, newest first, and the walks of the last 90 days with their
  notes and the requests they made. Field mode's Today shows the walk under way, or the
  route walked longest ago. The tab bar gains Walks.
- **Demo:** Kingsbrook's synthetic home sites are placed on twelve invented streets.

## Traces

| Feature | Trace |
|---|---|
| Checklist walk with photos | Cohort: Yardi Inspection Mobile, Quore inspections (FieldOperationsAudit) |
| A note becomes a request with its clock, fixed when seen | D02 §06 via decision 0008. Cohort gap. |
| Works with no signal, recorded once | Decision 0022 |

## Rulings held for the owner's veto

1. **A street is a `section` in the space tree.** Where none is on file, the walk goes in
   runs of twenty by site number. The Kingsbrook import from Rent Manager creates no
   streets, so its walks run that way until streets are entered.
2. **A note needs a photo**, as the approved design shows. A finding with no photo cannot be
   saved as a note. It can still be reported through Report something.
3. **A walk is started with signal.** Once it is open, it works with none. Starting needs
   the server, because that is when the home sites are fixed.
4. **The walk is complete only when every home site has every check.** A walk left part way
   stays open and resumes where it stopped. It is never closed short.
5. **The checklist is edited in the data for now**, by retiring or adding checks per asset.
   The edit screen waits for the asset settings screen.

## Not in this change

The punch list screen and recovery in the field (PR 4). Checklists for multifamily, mixed
use and hospitality, which arrive with those assets. Nearest home sites by location. A walk
schedule or reminders, which wait for notifications.
