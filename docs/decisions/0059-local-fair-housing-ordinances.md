# 0059. Local fair housing ordinances for the portfolio

Date: 2026-12-09 · Status: accepted · Traces to D17 S-17, decision 0056

## Context

Ara gave the five properties and their municipalities on 2026-12-09: Kingsbrook Estates (Almont), Keego Harbor (Keego Harbor), Twin Pines (Albion), Tallmadge Meadows (Tallmadge) and Crystal Downs (Whitehall Township). Under decision 0056, local law is researched now from public sources and confirmed by counsel afterward.

## Decision

- `fairhousing.place_review` records each search of a place: the date, whether classes were found and where we looked. The registry then says "no local ordinance found (searched …)" instead of "not yet researched". Notes appear beside the place, such as a boundary to confirm.
- City of Albion: the non-discrimination ordinance adds **education, height and weight** in housing. These rows are marked inferred. The ordinance text was not read. The classes come from a city contract clause that applies them to housing "pursuant to City Ordinance" (Council packet, 5 October 2020).
- No added class was found for Keego Harbor, Almont Township, Tallmadge Charter Township or Whitehall Township, or for Calhoun, Oakland, Lapeer, Ottawa or Muskegon County.

## Rulings held for the owner's veto

- Kingsbrook Estates (4600 N. Van Dyke Road) is treated as being in Almont Township, not the Village of Almont.
- Tallmadge Meadows (11630 14th Ave NW, which has a Grand Rapids mailing address) is treated as being in Tallmadge Charter Township, Ottawa County, outside the City of Grand Rapids.
- Twin Pines is treated as being inside the City of Albion. If it is in Albion Township instead, the three Albion classes do not apply. Applying them anyway costs nothing, because the platform never asks about education, height or weight.
- Counsel confirms each place under D17 S-17. That review does not hold the work.
