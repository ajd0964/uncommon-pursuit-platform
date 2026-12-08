# 0030. One timeline for every household

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner wrote that "each resident card [should] include all activity with the resident. Transactions, communications, notices, and etc." The household record showed recent ledger lines, requests and an eight-line list of record changes, each in its own card. Nothing put them in one order.

Cohort trace: AppFolio, Entrata and Buildium each keep a per-tenant activity log that combines payments, messages and notes (public product pages, research pass of 2026-12-04). This decision closes that gap in the cohort, and goes past it by reading straight from the system of record.

## Decision

1. **The timeline** (`upp.web.timeline`) is assembled from the records themselves, newest first. Nothing is copied into a separate log:
   - **Money:** every receivable posting, with the balance after it.
   - **Notices:** eviction matters opened and closed, each eviction step, and promises to pay with their status and their withdrawal.
   - **Service:** requests reported and every event on them.
   - **Lease:** in force, signatures, moves, renewal offers and decisions, and welcome moments.
   - **Documents:** each document filed.
   - **Changes:** every recorded change to the household's records, who made it and why.
2. **Communications** is a kind of its own and stays empty until messaging is connected (PR G). From then on, every text, call and email with the household, in either direction, lands here.
3. **Where it shows.**
   - **The Activity tab** (/team/residents/{id}/activity) shows the whole timeline, with a count per kind and a filter.
   - **The Overview's Activity card** shows the latest eight entries and links to the tab.
   - **Statement and lease** link to the tab as well.
4. **Time.** An entry that carries only a date (an eviction step, a move) shows its date only, and sorts at the start of that day in the property's time zone. A step dated in the future is marked Scheduled.

## Rulings held for the owner's veto

- The Changes kind reads the property's most recent 400 audited changes, narrowed to the household. Older changes stay in the audit trail.
- Entries recorded by the demonstration setup are shown as "Demonstration setup".
