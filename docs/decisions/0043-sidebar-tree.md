# 0043. The console sidebar is a tree

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner wrote that the sidebar is "hierarchical and collapsible as well as hideable". Hiding the whole sidebar shipped in decision 0038. This decision adds the hierarchy: sections that fold, and pages that carry their own sub-pages.

Trace: the owner's direction of 2026-12-08. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

- The rail is data (`upp.web.rail.TREE`): sections, each with pages, and a page may carry sub-pages. The template draws every level the same way, and a later role editor can hide an entry by its key.
- A section label folds and unfolds its section. A small arrow to the left of a page folds and unfolds that page's sub-pages.
- One entry is current: a sub-page that owns the path beats its parent, so Reviews, not Community, is current on the Reviews tab. The branch and section holding the current page are always drawn open.
- What is folded is kept in one cookie (`upp_rail_fold`, path `/team`) listing only the keys that differ from the default, and the page is drawn with it, so it arrives the way it was left with no flash. Without script each arrow is a link to `/team/rail/fold`, which flips one key and returns to the same page, only ever inside the console.
- Every toggle reports its state to screen readers (`aria-expanded`, `aria-controls`).
- Each entry names the catalog feature whose View shows it (`rail.FEATURES`, decision 0040). An entry the caller cannot View is left out with its sub-pages, and an empty section is not drawn. Today is shown to every team member. Administration (Roles And Permissions) is its own section.
- On a phone the tree flattens back to the bottom tab bar; its tabs are unchanged.

## Rulings held for the owner's veto

- Defaults: every section open, every page's sub-pages closed.
- The hierarchy as built: Service carries Unit Inspections; Community carries Site Map, Reviews and Market; General Ledger carries Trial Balance; Card Payments carries Onboarding; Units owns the unit type pages; Surveys (decision 0039) sits under Insight with its follow-up count. Unit Inspections moves from a top-level Operate entry to under Service.
- The fold state follows the browser, not the person, as in decision 0038.
