# 0058. The team copilot, first answer: the brief before an interaction

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

AI-2 of the AI Strategy (`architecture/ai/AIStrategyMemo_2026-12-08_v01.md`) is the team copilot: register A07 (pre-interaction Dossier brief), A16 (workspace copilot) and A49 (governed metric questions). This PR builds A07 and the insight path every L0 feature needs. A16 and A49 follow in AI-2b.

Trace: D04 §03 (the Resident Intelligence Dossier is consulted before every interaction); D24 §11 (no speculation or inference recorded); D16 §03 Question 1 (better information and freed time for the team). Register functions F02.02 and F03.10.

## Decision

1. **Insight on the record** (migration 0053). `ai.action` gains the status `answered` for an L0 answer. It needs text, never enters the review queue and cannot be reviewed. `upp.ai.service.insight` is the L0 path. It checks the switch, numbers the facts it is given, pseudonymizes, calls the engine, and keeps only lines that cite a fact it was given (the grounding check). Uncited lines are dropped and counted in the ledger.
2. **The brief** (`upp.ai.brief`). It reads the household's balance, open requests, open or broken promises, the last 90 days of activity (payments, not every charge) and the operational Dossier entries for the people on the lease. The model returns at most five lines, most useful first, each citing its records.
3. **Screens.**
   - The household screen gets a Before You Speak card. It shows the last brief, when it was read and for whom, and a Brief Me button.
   - Brief Me opens the brief with each line linked to the records it came from, beside the list of everything it read.
   - When A07 is off at the community, the card says so. A role without the copilot does not see the card at all.
4. **Access.** The catalog adds `ai.copilot` (View and Add) and a guard for `/team/residents/{id}/brief`.
   - View and Add: district and property managers, leasing consultants and community ambassadors.
   - View only: the asset manager.

## Rulings held for the owner's veto

- Discretionary Dossier entries are left out of the brief. They were shared for a stated purpose, and a brief is not that purpose.
- The brief is read, not kept on the household. It lives only in the AI ledger, as the record of what AI said and when.
- At most five lines, from the last 90 days of activity.
- A line that cites nothing on the record is dropped, not shown with a warning.
