# 0048. Request details: coming in, best times, the resident's photos and the rating link

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

Elevated Living's maintenance requests carry a category, photos, entry permission and a preferred time, and every closed job asks for a rating (teardown E04 and E05, `research/resident-apps/ElevatedLivingHappiNestTeardown_2026-12-08_v01.md`). Main had the request, its clocks and its status, but none of the access details, no resident photos, and no rating from the request itself. Third PR of the absorption queue in `architecture/ElevatedLivingHappiNestCoverage_2026-12-08_v01.md`.

Trace: register F06.04 (resident service requests) and F11.11 (satisfaction); D16 v80 (maintenance status among the few app messages); D02 v157 §06 (the clocks, untouched here).

## Decision

1. **`service.issue_access`** (migration 0043): entry (`may_enter`, `call_first`, `be_home`), best times (weekday mornings, afternoons, evenings; Saturday mornings), pets, and a note for the technician. Append-only; the latest row is in force (`service.issue_access_now`), so the record shows what the resident had told us when the technician arrived. The resident who reported the request adds rows while it is open or in progress; the team reads it in scope.
2. **The resident's own photos**: up to three "before" photos on their own open request, through new reporter policies on `service.issue_photo`. They are shown apart from the visit's own before photos, so the technician's photo step still stands (decision 0021).
3. **Where it shows**: the resident's request form and request page (with "Change" while open), the team request (a Coming In card first in the side column) and the field phone (above the steps).
4. **The rating on every closed job is the service survey** (decision 0039), not a second question. The resident's request page links to its open service survey.

## Rulings held for the owner's veto

- The form preselects "Call me first" when a resident says nothing else; with no details at all the team reads "Call before you go."
- Best times are four fixed windows, not a free calendar, until scheduling (E06) exists.
- Three photos per request from the resident; 15 MB each, as for field photos.
- A refused photo never loses the request: the request is recorded and the resident is told one photo could not be added.
- No gate or door codes in the note field's guidance; a code belongs to the access rail (queue item 11), not free text.
