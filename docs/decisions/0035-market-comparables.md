# 0035. Market comparables for every property (review pass PR H)

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for a dynamic, live Market comparables tab, and earlier (2026-12-07) for every KPI tile to be readable vs Budget, vs LY and vs Market. Decision 0027 built the selector; until now its Market basis said "No market source connected yet".

Trace: the owner's directions of 2026-12-07 and 2026-12-08. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

1. **Comps belong to a property** (migration 0032, schema `market`, `upp.market.service`). Each property keeps its own comp set (`market.comp`): name, operator, city, miles away, sites or units, year built, notes. A comp is taken out of the set, never deleted, and brought back with its history if added again.
2. **Readings are dated and never changed** (`market.observation`). Each reading carries the day observed, rent, occupancy or both, and its source: phone call, site visit, website, listing, market report or data feed, with a note. A correction is a new reading. Readings cannot be dated in the future. `market.latest` takes each comp's latest rent and latest occupancy separately, so a call that gave only occupancy does not hide last month's rent.
3. **The Market tab** on the property record (`/team/community/market`) shows the property's rent and occupancy against the market, the market rent range and median, how fresh the readings are, the comp set with each comp's latest reading and its gap to ours, and the recent readings. The team can add a comp, record a reading, load a market report (CSV, many readings at once; a comp the file names that is not yet in the set is added), take a comp out, and export the set (`<SC>_MarketComps_<date>_v01.csv`).
4. **vs Market on the portfolio.** The Occupancy and Charges tiles now read from the comps of every asset in view: market occupancy weighted by each asset's units, and average base rent against market rent weighted by occupied units. Each line says how many of the assets have a market figure. Open balance is no longer offered on the Market basis, because comps do not report it.

## Rulings held for the owner's veto

- A reading is fresh for 90 days. Older readings are shown, marked Stale in plum, and left out of every market figure.
- A market figure needs at least 3 fresh comps, so one phone call never stands in for a market. Below that the tile says how many it has.
- Our rent, for comparison, is the average home site or apartment rent on current leases (charge codes `lot_rent` and `rent`), without fees or home rent, so it is read on the same terms as a comp's asking rent.
- A property's market average is a simple average of its comps, not weighted by their size.
- A market report loads whole or not at all; one bad row refuses the file and names the row.

## Outside dependency

A licensed comps data feed would keep readings current without calls. The `feed` source is reserved for it. Choosing a provider is the owner's decision; nothing here depends on it.
