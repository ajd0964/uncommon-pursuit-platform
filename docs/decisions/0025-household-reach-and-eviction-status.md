# 0025. Call, Text and Email on the household; eviction status; one inset

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner commented on the approved mockups on 2026-12-07:

- the household record should carry Email and SMS as buttons alongside Call;
- the household header should say whether the resident is in eviction status;
- every box should have the same left and right padding;
- text should never be cramped.

The built console had no contact buttons. It also had no record of a legal matter. Its insets were mixed, at 10, 12 and 14 px. Its KPI tile labels were cut off with an ellipsis.

## Decision

1. **Reach.** The household header carries Call, Text and Email, side by side.
   - Each button uses the first person on the lease who holds that channel.
   - Call uses a voice number, or else the mobile number.
   - Text uses only a number held as mobile (`sms`).
   - Email uses an email address.
   - A missing channel shows its button greyed out, with the reason ("No mobile number on file").
   - The buttons are `tel:`, `sms:` and `mailto:` links, so the team member's own phone or mail client makes the contact.
   - The People card lists each number once and labels it Mobile or Phone.
2. **Eviction status** is a legal matter on the lease (migration 0023):
   - **Matter.** `agreement.legal_matter` holds the reason and, once filed, the case number and the court. It closes once, with its outcome. A lease has at most one open matter.
   - **Steps.** `agreement.legal_step` is append-only. Each step is dated the day it happened, so the record reads as a docket.
   - **Wording.** The stages follow Michigan summary proceedings: notice served (demand for possession or notice to quit), complaint filed, hearing set, judgment entered, order of eviction requested, order of eviction issued, possession returned. Source: City of Detroit, "Steps to Eviction", detroitmi.gov/node/39576, read 2026-12-08.
   - **Where it shows.** The latest step is the status. It shows as a plum badge in the household header, on Households and on Open balance, and as an Eviction card with the docket.
   - **Who.** Matters are team-only and audited.
3. **One inset.** `--inset: 14px` is the single left and right inset for every box: KPI tiles, card headers and bodies, tables, footers, lists, the filter bar and the reports library.
   - KPI labels and notes wrap at whole words and never truncate.
   - Wrapped cells get line height 1.45.
   - Forms inside console cards keep the console's scale: 13 px on the desk, and 16 px on phones so iOS does not zoom.

## Rulings held for the owner's veto

- Text is offered only to a number recorded as mobile. A voice-only number gets Call and no Text.
- Contact buttons hand off to the team member's own device. A texting service that logs each message (and checks the consent ledger) waits for notifications (E05), with the collections workflow.
- Only a hearing may be dated in the future. Every other step is dated on or before today, and no earlier than the step already recorded.
- A notice can be recorded on any household that holds a home site, including converted leases not yet signed on the platform.
- The platform records what happened and when. It gives no legal advice and never takes a step on its own.
- The outcomes are: paid and dismissed, payment plan agreed, dismissed, resident moved out, possession returned, withdrawn.

## Demonstration data

The demonstration builds invented contacts: numbers in the 555-0100 to 555-0199 block, and emails on resident.example. Every seventh person has a landline only. It also builds one nonpayment matter on the household owing the most: case DEMO-26-0001-LT, "Demonstration District Court", with a hearing six days ahead.
