# 0021. Field mode: the day and requests worked on site (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the field operations design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The owner's standing requirement (2026-12-07): the platform is built for operations in the
field as well. The console resizes to a phone but is not built for a team member on site.
The field operations audit (FieldOperationsAudit_2026-12-07_v01) found six gaps; this is
the first of four pull requests that close them, on the approved mockup
(MockupFieldOperations_2026-12-07_v01, screens 1 and 2).

## What changes

- **Field mode** (`/field`): its own phone-first layout with 48 px targets, 15 px type, a
  fixed tab bar and a fixed action dock. Reached from the console rail ("Field mode") and
  from the console's Today on a phone.
- **The day** (`/field`): the holder's requests at the asset in scope, past the clock first
  and then by due time, then requests not yet assigned, then open move-in punch lists. The
  Lineup line shows whether today's Lineup was held and the standard of the day.
- **A request on site** (`/field/requests/{id}`): the resident's own words, the clock as
  fixed when reported, and six steps, each one tap or one line: arrived, before photos,
  what was found, parts used, after photos, the resident's typed name or a note left at the
  door. Resolve is open once arrival, an after photo and the sign-off (or note) are
  recorded; otherwise the dock names what is still to do.
- **Records**: the steps are entries on the request's append-only history
  (`service.issue_event`, new kinds arrived, found, parts, signed, note_left). Photos are
  kept in `service.issue_photo` (migration 0019), append-only, under the same row-level
  security as the request, and served only to the request's own community.
- **Demo**: the two maintenance requests are assigned to the demonstration team member, and
  a punch list is planned for the household moving in, so the day shows real work.

## Traces

| Feature | Trace |
|---|---|
| Clock fixed when reported, own words kept | D02 §06 via decision 0008 |
| Punch list due 48 hours before move-in, keys at 100% | D02 §06 via decision 0008 |
| Lineup and standard of the day | D02 §06 via decision 0008 |
| Arrive, photos, notes, parts, sign-off | Cohort: Yardi Maintenance Mobile, AppWork (FieldOperationsAudit) |
| The clock in the technician's hand | Cohort gap (FieldOperationsAudit) |

## Rulings held for the owner's veto

1. **Arriving on site counts as the first response** when none has been recorded: the
   resident has been answered in person.
2. **An after photo is required to resolve on site**, as AppWork requires proof of work.
   The console's resolve (with a note) stays for requests closed without a visit, such as
   an inquiry answered by phone.
3. **The resident signs by typing their name** on the team member's phone; a drawn
   signature waits for counsel's review of electronic evidence (decision 0011).
4. **Walking order is home site number** until home sites carry map positions.
5. **Photos are kept in the database** like documents (decision 0011), up to 15 MB each,
   JPEG, PNG, WebP or HEIC, until object storage arrives with deployment (E06).

## Not in this change

Offline save and sync (field PR 2), home site walks (PR 3), the punch list screen and
recovery in the field (PR 4), and Report something from the tab bar (with PR 2).
