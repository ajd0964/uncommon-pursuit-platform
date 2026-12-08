# 0026. Promise to Pay

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-07 the owner asked, in a comment on the open-balance phone mockup, for "a feature called PTP (Promise to Pay)".

The cohort already tracks promises. Nurture Boss "Payments & Delinquency AI" (nurtureboss.io/payment-collections-and-delinquency-ai, read 2026-12-08) offers to:

- "Automatically log a promise to pay when a resident commits to one, or let your team add one manually";
- "Notify your on-site team of every open promise to pay";
- "Flag the moment a promise is missed, and confirm the moment it's kept".

The platform's open balance said that promises "arrive with the collections workflow".

## Decision

1. **The record.** `agreement.promise_to_pay` (migration 0024) holds:
   - the amount;
   - the day the promise was made;
   - the day it will be paid by;
   - how it was made: phone call, in person, text, email, resident portal or letter;
   - optionally, the resident's words;
   - who recorded it.

   A promise is recorded once and never edited. It can be withdrawn once, with its reason. It is audited and covered by RLS.
2. **Status is read from the ledger, never typed.** Payments count toward a promise when they are recorded after it and received on or before the day promised. The view `agreement.promise_progress` sums them. Each promise is in one status:
   - **kept:** the payments reach the amount;
   - **withdrawn:** the team took it back, with its reason;
   - **replaced:** a newer promise was recorded while this one was still open;
   - **broken:** the day passed without the amount;
   - **due today** or **open:** the day promised is today or ahead.

   The community's own day decides when a promise turns broken.
3. **Where it shows.**
   - **Household header:** a pill, which is plum when broken and never red.
   - **Balance card:** the promise with a meter of what has been received toward it, its earlier promises, and the forms to record or withdraw one.
   - **Open balance:** a Promise column, which stays visible on phones. There are filters for Promise open, Promise broken and No promise in force. Next steps counts open and broken promises.
   - **Open balance CSV:** the promise status, its amount, its day and what has been received toward it.

## Rulings held for the owner's veto

- A promise may run at most 45 days ahead.
- A payment made before the promise was recorded does not count toward it.
- There is no grace day. A promise is broken on the first day after the day promised.
- A newer promise replaces an open one, but a kept promise stays kept.
- Promises can be recorded only on households that owe. The amount defaults to the whole balance.
- Reminders to the resident and to the team wait for notifications (E05). Payment plans with installments are a separate later feature.

## Demonstration data

The demonstration builds three invented promises on households that owe: two open and one broken.
