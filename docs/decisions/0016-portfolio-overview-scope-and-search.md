# 0016. Institutional design system, portfolio overview, scope and search (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the institutional design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The owner judged the MVP+ console short of an institutional application on "density and
depth of information". An audit against the asset management and property management cohort
(design file InstitutionalGradeAudit_2026-12-07_v01, public sources cited and dated) found the
console had no portfolio level: every screen began and ended at one community. The owner
approved the redesign as the build target. This change is the first of five pull requests:
the design system, the shell (scope selector, global search, rail) and the portfolio
overview. Asset detail, household and ledger, open balance and service, and reports follow.

## What changes

- **Design system.** `static/console.css`, scoped under `.inst`, keeps decision 0015's
  palette and Inter type and adds the dense grammar: 13 px base, 32 px table rows, KPI tiles
  carrying value, basis and comparison, cards, a status pill set and chart tokens. Chart
  colours by asset class (manufactured housing #6236A0, multifamily #A07CD0, mixed use
  #B98A2E, hospitality #00928F) passed the colour validator on white. Bars are SVG, because
  the content security policy forbids inline styles.
- **Portfolio overview** at `/team/portfolio`: eight KPIs (occupancy, charges per month,
  income year to date, open balance, deposits held, operating cash, open service requests,
  on-time rate over 30 days), receivables by month end, occupancy by class with each asset,
  a watch list, and the assets table grouped by class with a totals row and CSV export
  (`PortfolioAssets_<date>_v01.csv`). Every figure is read from the ledger, agreements and
  service records the team member can reach under row-level security; nothing is estimated.
- **Scope.** A selector in the header moves between the portfolio and one asset. The choice
  is a cookie (`upp_scope`, path `/team`) that narrows the asset screens to one asset; it
  never widens access, because the asset must already be reachable under the member's grants,
  and a forged value falls back to the first reachable asset. The redirect after a scope
  change accepts only a `/team` path.
- **Search** at `/team/search` covers assets, households, home sites and service requests
  across every asset the member can reach.
- **Demo.** Two synthetic companion communities (Cedar Hollow, Willow Bend) and an asset
  manager login give the portfolio level something to aggregate. Synthetic data only.

## Traces

| Feature | Trace |
|---|---|
| Portfolio level, scope selector | Cohort gap: audit finding 1 (Yardi Elevate, RealPage BI portfolio views) |
| KPI with basis and comparison | Audit finding 2 |
| Dense tables, totals rows, CSV export | Audit findings 3 and 5; decision 0015 density |
| Watch list, not-yet-meaningful states | Audit finding 9 (degenerate states) |
| Global search | Audit finding 7 |
| Accounting group in the rail | Audit finding 8 |
| Service clocks on the watch list | D02 §06 response and resolution clocks (ADR 0008) |
| Plum urgency, red only for negative values | Decision 0015 ruling |

## Rulings held for the owner's veto

1. **Open balance means what households owe**: the sum of positive balances per agreement,
   the same figure the open balance screen shows. Net receivables (after credits) are shown
   beside it, not in its place.
2. **Not yet meaningful.** A trend line needs at least three month ends on the platform; an
   on-time rate needs at least ten clocked requests; NOI is withheld until expenses post.
   Until then the tile says so rather than showing a figure that would mislead.
3. **Watch list rules.** A request past its D02 §06 clock is Risk; open balance at or above
   10% of monthly charges, occupancy below 90% and leases not yet signed are Watch.
4. **Budget and prior-year comparisons** appear only once budgets are loaded and a year has
   closed on the platform; they are never estimated.

## Not in this change

Asset detail, household, general ledger, open balance and service redesigns; the reports
library and scheduling; saved views and bulk actions. The existing community and household
screens render inside the new shell until their pull requests land.
