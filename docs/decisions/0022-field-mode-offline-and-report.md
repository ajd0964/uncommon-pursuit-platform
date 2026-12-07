# 0022. Field mode: working without signal, and Report something (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the field operations design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

Field PR 2 of 4 on the approved design (FieldOperationsAudit_2026-12-07_v01, mockup screen
6). Home sites and back lots have weak signal; a team member must be able to keep working
and lose nothing. The cohort's field apps all work offline (Yardi Maintenance Mobile,
Entrata Facilities, AppWork); none of the pages read shows a request's clock surviving the
gap, which this keeps.

## What changes

- **Saved on the phone first.** Field mode registers a service worker (`/field/sw.js`,
  scope `/field`) that keeps field pages and styles on the phone, network first. Every field
  form is sent with an id made on the phone and the phone's time. With no signal the action
  waits in the phone's storage (IndexedDB) and is sent, in the order made, when signal
  returns. A strip under the header always says how many changes are waiting, and the step
  shows "Saved on this phone".
- **Recorded once.** `service.field_submission` (migration 0020) keeps one row per phone id,
  append-only, with the phone's time, the time used and the time received, visible only to
  the team member who sent it. An action sent twice is recorded once.
- **Report something** (`/field/report`, the centre of the tab bar): a photo, the home site
  (or blank for a common area), one of four categories and one line. The request is recorded
  as staff observed, with its clock from the category's standard starting at the phone's
  time, and the photo as its before photo. The page works with no signal.
- **No signal page** (`/field/offline`) for a page not yet saved on the phone.

## Traces

| Feature | Trace |
|---|---|
| Offline save and sync | Cohort: Yardi Maintenance Mobile, Entrata Facilities, AppWork (FieldOperationsAudit) |
| Clock from the moment recorded, fixed | D02 §06 via decision 0008 |
| Report by the team, staff observed | Decision 0008 (one record for every need, any channel) |

## Rulings held for the owner's veto

1. **The phone's time is used when it is no more than five minutes ahead of the server and
   no more than three days old**, and never earlier than the request was reported; otherwise
   the server's time is used. Both times are kept.
2. **A change waiting more than the session's eight hours** is held on the phone until the
   team member signs in again; the strip says so. Nothing is dropped.
3. **Once the server answers, the change leaves the phone**, whether it was recorded or
   refused (a refusal is shown on the request); a change is retried only when there was no
   signal.
4. **Home site is chosen by number**, typed or picked; the nearest sites by location wait
   for map positions (decision 0021 ruling 4).
5. **Field mode's report offers four categories** (routine and emergency maintenance, noise
   or neighbor concern, other). Inquiries, tours and rights requests come from residents
   and prospects, not from a walk.

## Not in this change

Home site walks (field PR 3), the punch list screen and recovery in the field (PR 4),
background sync while the page is closed (the queue sends the next time field mode opens).
