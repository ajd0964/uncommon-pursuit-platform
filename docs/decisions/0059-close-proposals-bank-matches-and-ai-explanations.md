# 0059. Close proposals: computed bank matches and AI-drafted explanations, decided by a person

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-09: "accounting has to have a formal monthly and year end close procedure, finalized by human, tasks delegated to AI agents that completed specialized reconciliation and month end / year end close tasks." Decision 0057 built the procedure, the seventeen computed agents and the person's sign-off, and left the words (variance explanations, reconciling items) to this stage. The owner approved this stage on 2026-12-09.

Canon trace (read on the canon folder 2026-12-09 for decision 0057; no canon document governs reconciliation or AI drafting, so those trace to the cohort):

- D06 v64 §06 Financial Performance: "Every variance is explained. Not in footnotes, in the body of the report."
- D16 v80 §03 Technology Selection, Question 1: technology gives the team context and freed time and never removes a person; §11: the Principal authorizes each outside integration.
- D07 v68 §14: a model provider processing resident data is a technology vendor, so activation on real resident data waits for its data processing agreement.

Cohort trace (public pages, cited in /mnt/project-files/architecture/accounting/MonthEndYearEndCloseSpec_2026-12-09_v01.md): BlackLine Verity Prepare and Verity Flux (agents prepare matches and commentary; a person signs off), FloQast AI agents, Numeric (flux commentary drafted from the transactions behind the line), AppFolio Realm-X Accounting Performer (bank reconciliation under supervision). AI register A25 (Bank reconciliation matching, L1) and A27 (Variance and close commentary, L1), owned by the close by agreement with the AI thread.

## Decision

1. **Proposals** (`close.proposal`, append-only): a close task carries proposals for a person to decide. Nothing a proposal names changes the books, the bank matches or the reconciliation until a person accepts it.
2. **Bank matches (A25)**: for every bank line the bank's own matching (`auto_match`, three-day window) left open on the statements covering the period end, the close looks for the postings that clear it, by rules a reviewer can read, in order: one posting of the same amount from 10 days before to 5 days after, nearest first; every posting of one day adding to the line; two or three of the 20 nearest postings adding to it exactly. The matching is computed and works with AI switched off. Where A25 is on for the entity, AI also writes two or three sentences on why the postings clear the line and what to confirm. Accepting records the match as the person's (`rule = manual`, `matched_by` the person) and recomputes the reconciliation. A discarded line is proposed again on the next run. The person completes a tied reconciliation from the close; the database still refuses one that does not tie.
3. **Variance explanations (A27)**: on a flux task, where A27 is on for the entity, AI drafts the explanation of each flagged line no one has explained, from the line's figures, its postings by source and its eight largest postings. The person uses the draft as written, edits it, or discards it. A used draft becomes the person's explanation (`close.flux_note`) naming the AI action; the AI review records approved or edited.
4. **Every AI call goes through `upp.ai.service.draft`** (decision 0054): the switch (off by default; only the Principal switches it on), the protected-trait filter, the pseudonymizer (the names of every party on the postings sent are replaced before the call), the Register check, the fair housing wording guard and the chained action ledger. The wording guard gains the surface `report`, since close commentary is read by owners and investors.
5. **Only a person decides** (`close.proposal_decision`, append-only, one per proposal; an organization or agent is refused by the database). Accept and use need Edit on the close; asking for proposals needs Add.

## Rulings held for the owner's veto

- The match window is 10 days before and 5 days after the bank line; combinations stop at three postings among the 20 nearest.
- A match proposal stands without AI; AI only explains it.
- AI drafts are asked for by a person (a button), not run automatically when the agents prepare.
- Close commentary passes the fair housing wording guard under the new surface `report`.

## Consequences

- AI drafts made here also appear in the AI review queue (`/team/ai`). Deciding them in the close keeps the explanation and the match with the decision; a draft reviewed in the queue first is prefilled with the reviewer's words when the close uses it.
- Activation on real resident data still waits for the model provider's data processing agreement (D07 §14), the written D16 §03 evaluation and the Principal's authorization (D16 §11); until then the demonstration engine drafts.
