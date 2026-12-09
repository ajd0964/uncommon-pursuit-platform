# 0055. Protected Class Registry by place

Date: 2026-12-09 · Status: accepted · Traces to D17 S-17 (Protected Class Registry), D02 (Fair Housing), decision 0053

## Context

D17 S-17 requires each property's registry of protected classes: the federal baseline, the state's additions and any local ordinance, updated annually by Fair Housing counsel. Ara directed (2026-12-09) that local ordinances be researched now from public sources and confirmed by counsel afterward, so counsel's review does not hold the work.

## Decision

- `fairhousing.protected_class` holds each protected class by place (`US`, `US-MI`, `US-MI/<county>`, `US-MI/<municipality>`), with its citation, public source, the date read, confirmed or inferred, counsel's review (pending until counsel marks it) and the period in force. A row is recorded once; only its period may close and counsel's review be recorded. Nothing is deleted.
- `fairhousing.property_place` records each property's county and municipality. The federal and state layers come from the property's own jurisdiction.
- The Fair Housing screen shows the registry for the property, names what is missing (an unrecorded place, or a place with nothing researched yet) and counts rows awaiting counsel.
- Seeded: the seven federal classes (42 U.S.C. 3604) and Michigan's additions under MCL 37.2502 (age, marital status, sexual orientation, gender identity or expression, and source of income for owners of five or more units, from 2024 PA 180). Read 2026-12-08. Each seeded row is in force from the date it was read.
- Local rows load by migration once each property's municipality is known and its code is read.

## Rulings held for the owner's veto

- Places are written as the state code and the place's own name (`US-MI/City of Grand Rapids`). This avoids a separate gazetteer.
- Disability is carried once, at the federal level. Michigan's Persons with Disabilities Civil Rights Act adds no separate class row.
