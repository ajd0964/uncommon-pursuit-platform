# 0079. The notification center

Date: 2026-12-11
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-10 the owner said the system needs a notification feature. The platform already
told people things in pieces: a text when a package arrives (decision 0041), a broadcast
(decision 0032), the Daily Resident Digest (decision 0044), the communications suite's
messages and calls, and the Steward's reviewed drafts. Nothing gathered them for the person
reading, counted what was unread, let a person choose how to be reached, or kept quiet at
night. The specification (`architecture/comms/NotificationCenterSpec_2026-12-10_v01.md` in
the project files) sets the canon requirements and the cohort it exceeds.

The canon governs the words and the timing: D16 v80 Rule 5 (no promotional content through
the app; push wording approved by the General Manager), D02 §06 (response clocks), D04 §05A
(the Digest is the General Manager's), D13 v85 (a crisis notice reaches everyone within
sixty minutes by push then email), and the fair housing floor on every resident-facing
sentence (decision 0053).

## Decision

1. **One inbox per person, on every door.** Schema `notify` holds one row per person per
   event (`notify.notification`), its outside deliveries (`notify.delivery`, one row per
   channel, status forward-only), the person's schedule (`notify.setting`), their channel
   choices (`notify.preference`, append-only), their push devices (`notify.push_subscription`)
   and summary runs. A bell with the unread count sits in the console header, the resident
   portal, the vendor portal and the field app. `/notifications` lists unread, all, saved and
   done; `/notifications/settings` holds the choices.
2. **Kinds, categories and defaults are code.** `upp.notify.catalog` names every kind with
   its category, canon trace, priority and the channels each door takes before a person
   chooses. Security and emergency notices are locked: every channel, never switched off.
   Every other category is the person's to switch per channel.
3. **Outside delivery reuses the communications suite.** Email and text go through
   `upp.comms.service.send`, so consent, STOP, the fair housing floor and the message record
   all hold. Web push is built in-house to RFC 8030, 8291 and 8292 (VAPID), with the keys in
   `UPP_VAPID_PRIVATE_KEY` and `UPP_VAPID_SUBJECT`.
4. **Quiet hours hold, urgent breaks through.** Text and push wait for the end of quiet hours
   (a resident's default is 21:00 to 08:00 at the property; a team member sets their own);
   urgent kinds go at once. A person may bundle email into one summary at an hour they
   choose. Held and bundled deliveries are released by `upp.notify.deliver.run_due` (console
   button and `python -m upp.notify run`) until the job runner (E06) carries it.
5. **Nobody hears the same thing twice.** An event another system already carried outside
   (the package text, a broadcast, the Digest) is written to the inbox only.
6. **Team routing follows rights.** A team event goes to every holder of the right that acts
   on it at the property (`notify.holders`): a new request to Edit on service.requests, an
   invoice to Edit on acct.payables, a prepared close task to Edit on acct.close, a Steward
   draft to Edit on ai.review, an accommodation request to Edit on compliance.fair_housing.
7. **The log is a feature.** `comms.notifications` (View, Edit) opens the delivery log at
   `/team/notifications` and the API's `/notifications/log`. Property Managers and District
   Managers hold it by default.
8. **The API carries it all.** `/api/v1/notifications`, counts, mark, read-all, settings,
   push key and devices, and the log, under the same functions as the screens.
9. **Telling never undoes doing.** Every emit runs in a savepoint; a failure is logged and
   the work it reports stands.

## Collision found on main

Main at cf88ed0 carried two migrations numbered 0068 (home details, pull request 85; payables
row security, pull request 86), so `alembic upgrade head` refused with multiple heads. Pull
request 87 renumbered the payables migration to 0070 (decision 0077); pull request 89 then
took 0071 and decision 0078 for the testing notes. This pull request takes migration 0072
(revises 0071) and decision 0079.

## Rulings held for the owner's veto

- Resident quiet hours default to 21:00 to 08:00 at the property; team members have none
  until they set them.
- Security and emergency categories cannot be switched off on any channel.
- The inbox shows ninety days; saved items stay.
- A new-device sign-in notice goes when the browser has not signed in within thirty days.
- A vendor hears of a payment issued in the inbox only (the remittance email already goes).
- Push notifications carry the title and body only, never a figure or a name beyond the
  person's own; the page they open carries the rest.
- `comms.notifications` View and Edit to Property Manager and District Manager; the
  Principal and Administrator hold it through their wildcard grants.
