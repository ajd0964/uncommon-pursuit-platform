# 0037. Room dimensions on the unit type screen

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for room dimensions on the unit type detail screen. Until now a unit type (`inventory.space_category`) was only a code and a name, and it had no screen of its own.

Trace: the owner's direction of 2026-12-08. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

1. **Unit type record** (`/team/unit-types/{id}`), linked from each home site's Site type and from the Units list. It shows floor area, occupancy, average monthly charges, rent per square foot, the rooms and the units of that type.
2. **Rooms of the plan** (migration 0034, `inventory.category_room`). Each room has a name, a kind, a length and a width in feet, and a stored area. Dimensions are shown as the trade writes them (13′ 6″) beside the decimal (13.5 × 12 ft). The team types a length as 13.5, 13' 6" or 13ft 6in. A room is taken out of the plan, never deleted.
3. **Bedrooms, bathrooms and a description** on the unit type, edited on the same screen. Bathrooms go in halves.

## Rulings held for the owner's veto

- Rooms belong to the unit type, the floor plan its units share. A single unit that differs from its plan is not recorded separately yet.
- Floor area is the sum of the rooms measured, not the outside dimensions of the home.
- Lengths are kept in feet to the hundredth and shown to the nearest inch.
