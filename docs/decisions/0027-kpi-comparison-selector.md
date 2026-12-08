# 0027. Compare every figure vs Budget, vs LY or vs Market

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-07 the owner commented on the portfolio overview mockup that the KPI tiles "should be a selector vs bud, vs LY, vs Market". The platform holds none of the data these comparisons need:

- there is no Budgets module yet;
- its first month end is November 30, 2026;
- no market source is connected.

The design system's rule on figures that are not yet meaningful applies: a figure that cannot be computed honestly is not estimated.

## Decision

1. **The selector.** A Compare selector sits above the portfolio's KPI strip with three choices: vs Budget, vs LY and vs Market. The choice is kept in the `upp_vs` cookie for a year. The default is vs Budget.
2. **The comparison line.** Every tile carries a line for the chosen basis. Until the data exists, the line says what it is waiting for:
   - "No 2026 budget loaded yet";
   - "From Nov 30, 2027", which is one year after the first month end on the platform;
   - "No market source connected yet".

   A tile with no meaningful comparison on a basis says "Not compared on this basis".
3. **Which tiles each basis covers** (`upp.web.compare.APPLIES`):
   - **Budget:** every tile except deposits held.
   - **Last year:** every tile.
   - **Market:** occupancy, charges per month and open balance only.
4. **KPI strip frame.** The strip now has one frame. Each tile is divided by a rule and is no longer a rounded box inside a box. This finishes the padding work of decision 0025.

## Rulings held for the owner's veto

- The default basis is vs Budget.
- The coverage of each basis is as set out above.
- Last-year comparisons begin on the first anniversary of the first month end. Partial-year figures are never compared.
- The selector is on the portfolio overview only for now. The asset record's figures can take it when budgets arrive.
