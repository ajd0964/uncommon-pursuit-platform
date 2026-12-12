# 0084. Defects found by the codebase review

Date: 2026-12-12
Status: accepted (fix PR S1 of the codebase review, qa/CodebaseSlopReview_2026-12-12_v01.md
in the project files; merged only on the owner's approval).

## Context

The whole-codebase review of 2026-12-12 (main at 20e2bc0) found ten defects that change what
a person sees or what the books say. Each was re-read in the code before it was fixed, and
each fix carries a test that fails on main.

## Decision

1. **Invited people meet the platform's password policy** (finding O4). Every invitation to
   the resident, team or vendor door sets its password through `payables.portal.set_password`,
   which checked 12 characters. It now applies `identity.secrets.password_problems`, the
   15-character policy with the blocklist (decision 0062), and the welcome page shows the
   policy's own words.
2. **A co-lessee taken off a lease is no longer told** (O1). `notify.service.lessees`, the
   broadcast audience and the survey audience read only lessees whose place on the lease has
   not ended. Which lease statuses count as living here (O2: the front desk leaves out draft
   leases, broadcasts and surveys include them) is not changed: most households in the
   demonstration community hold draft leases, so the rule waits for one living-household
   definition in fix PR S4.
3. **An opt-out with no channel stops every channel** (O3). `comms.may_reach` (migration
   0075) reads the latest consent row for the purpose on the channel used or on no channel,
   as `identity.has_consent` always has. Legal notices and SMS STOP keep their rules.
4. **A vendor payment is dated by the property's day** (M correctness C1). The issue entry was
   dated by the UTC clock, so an evening payment on the last day of a month posted into the
   next month, and marking it paid on the local issue day could be refused.
   `payables.service._at_property` turns the moment into the property's wall clock for both.
5. **Voiding a bill reverses one prepaid line per prepaid row** (C2). The void matched prepaid
   rows to lines by account and amount, so two equal lines with one prepaid both reversed
   against Prepaid expenses. Each prepaid row now matches one line.
6. **A mistyped date on the payables screens is refused on the page.** `team_payables` defined
   `_day` twice and the second, which raises, replaced the first for every caller, so a bad
   date gave a server error. The strict one is now `_service_day`, used only on entered lines.
7. **Offline field actions survive an expired session** (W2 correctness C2). `field.js` kept the
   queue only on a redirect to `/`; a signed-out request lands on `/sign-in`, so queued
   actions were dropped unrecorded. Both paths now keep the queue; the field cache name moves
   to v2 so phones take the new script.
8. **Rental homes count as units** in portfolio, benchmark, market and dashboard occupancy
   (W2-04). `team_portfolio.UNIT_TYPES` left out `home`, which the database counts as
   rentable.
9. **The close page shows only the platform's words** (W1-17). A refused close step put the
   exception text in `?problem=` and the page printed it, so any link could put words in an
   alert. A refused step now re-renders the page with the reason and status 422.
10. **The resident's "how we reach you" save is confirmed** (`reach_saved` registered).

## Consequences

- Migration 0075 and this decision take the next numbers after main at 20e2bc0. GAAP PR #94
  holds the same numbers; whichever merges second renumbers (repo rule of 2026-12-08).
- The vendor welcome page no longer states a minimum length of its own; it shows the policy.
