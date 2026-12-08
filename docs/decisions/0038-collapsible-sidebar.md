# 0038. The console sidebar folds away

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for the sidebar to be collapsible, to give wide tables and records the full width of the screen.

Trace: the owner's direction of 2026-12-08. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

- A button beside the wordmark in the top bar hides the sidebar and brings it back, with a short slide. The [ key does the same when no field has focus.
- The choice is kept in a cookie (`upp_rail`, path `/team`), and the page is rendered with it, so every page opens the way it was left with no flash.
- Without script, the button is a link to `/team/rail`, which flips the choice and returns to the same page. It only ever returns inside the console.
- The button reports its state to screen readers (`aria-expanded`, "Show the sidebar" or "Hide the sidebar").

## Rulings held for the owner's veto

- Folded means fully hidden, not a strip of icons: the rail has no icons, and none are added.
- Desktop only. On a phone the rail is already the bottom tab bar.
- The choice follows the browser, not the person, so it can differ between a desk and a laptop.
