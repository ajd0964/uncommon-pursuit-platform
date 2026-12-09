# 0059. Ask The Record: the copilot answers questions from governed figures only

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

This is AI-2b of the AI Strategy. Register A49 covers governed metric questions; A16 is the workspace copilot. The team asks in plain words, such as "how many households owe?" or "what is waiting for approval?", and gets an answer they can trust. Trace: D16 §03 Question 1 (better information, freed time) and register functions F02.02, F03.10 and F11.07.

## Decision

1. **Governed figures only** (`upp.ai.figures`). The copilot never writes a query.
   - It reads a fixed set of figures that the platform already shows on its screens, from the console's own counts. That is 16 counts plus the total owed and the requests past their response clock.
   - The figures are computed at the moment of the question for the communities in the asker's scope. Each one carries the screen it comes from.
   - It answers through the L0 insight path (decision 0058). A line that rests on no figure is dropped, so a question the figures cannot answer gets no answer rather than a guess.
2. **Ask The Record** (`/team/ask`, Insight rail entry "Ask").
   - Each line of the answer links to the figures it rests on, beside every figure it read.
   - If A49 is off at the community, the screen says so.
   - It is guarded by `ai.copilot`: Add asks, View reads. Migration 0054 records the route in the access catalog; there is no schema change.

## Rulings held for the owner's veto

- No generated SQL and no outside index. When a question needs a figure the list lacks, the figure is added to the list in code, with its screen, not invented.
- Canon answers with section citations wait. The canon lives on the owner's device and is not in the platform, so there is nothing yet to cite from. Loading the governing canon documents into the platform as read-only text is the owner's call (D16 §11) before that feature is built.
