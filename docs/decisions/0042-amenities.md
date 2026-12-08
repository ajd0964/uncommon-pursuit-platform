# 0042. Amenities and rentable amenities

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for an Amenities section, including rentable amenities.

Trace: the owner's direction of 2026-12-08. The inventory's single calendar (migration 0006, `inventory.occupancy_claim` with its no-double-booking exclusion constraint) was built so that every kind of stay or hold shares one model; amenity bookings are the first use of it beyond leases. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

1. **A register per property** (migration 0038, schema `amenity`, `upp.amenity.service`). Each amenity keeps its name, kind, location, capacity, description, house rules, photos and weekly opening hours. It is one of three kinds of access: open (used without booking: pool, fitness room, playground, laundry), reserved by the hour, day or night (clubhouse, guest suite, event space, sport court), or rented by the month (storage, RV and boat lots, garages, parking). Amenities are retired, never deleted.
2. **Units on the inventory.** A reserved or rented amenity holds its units as inventory spaces under one category, with two new occupancy modes and claim reasons, `amenity_booking` and `amenity_rental`. Every booking is an occupancy claim, so the database refuses a second booking that overlaps the first on the same unit. Amenity categories never count as home sites or unit types.
3. **Booking engine.** One unit of work places the claim, picks the first free unit under a lock on the amenity, bills the fee (client invoice to Amenity revenue) and the refundable deposit (journal entry to Amenity deposits held), and records the booking with the waiver it accepted, by its words' fingerprint. Both accounts are added to an entity's books on first use. A monthly rental adds a monthly line to the household's lease, so the rent run bills it; the first, part month is billed at once with the period the run would use, so it is never billed twice.
4. **Credits, never deletions** (`ledger.charge_credit`). Cancelling credits the charges with their reason and posting; the open amount of every charge now allows for its credits. Ending a rental stops the lease line and credits any month billed past the end for the days unused. A deposit is returned as a credit on the household's account; any part kept is posted to Damage recoveries with its reason.
5. **Screens.** Team console: Amenities in the rail and on the property record's tabs; the register with figures (booked today, rentals let, monthly rental income, deposits to settle) and bookings by view; each amenity's record with photos, rules, terms, hours, units, a week's calendar by unit, a unit roster for rentals, and booking on a household's behalf; each booking's record, where it is cancelled, a rental ended or a deposit settled. Every holder shown has Call, Text and Email. Resident portal: an Amenities tab with each amenity's card, availability by day (taken, never by whom), booking with the waiver read and accepted, and My Bookings with cancellation. Every booking, cancellation, rental end and deposit settlement is on the household's timeline.
6. **Roles.** Amenities is a feature of the role catalog (decision 0040), `service.amenities`, traced to register F06.09, with Delete meaning an amenity retired, a booking cancelled or a rental ended. Starting grants: Principal and Property Manager all rights; District Manager and Community Ambassador view, add and edit; Leasing Consultant view and add; Maintenance Supervisor, Asset Manager, Controller and Accountant view. The resident door's Packages And Amenities feature is now live (F06.09, F03.04). Two widgets join the library: Amenity Bookings Today (a figure) and Amenity Bookings (a card with New Booking). Migration 0038 writes the catalog and adds the new grant to each starting role still in the database, leaving any role that already names the feature as it is. On the live dashboard (decision 0040), Amenity Bookings Today counts today's bookings with the next seven days and deposits to settle, and the Amenity Bookings card lists the next six bookings with each holder's Call, Text and Email. The route guard asks Add or Edit, not Delete, to cancel a booking or end a rental, so the front desk can do both.

## Rulings held for the owner's veto

- A booking's fee and deposit are due the day it is booked.
- Cancelling at least 48 hours before the start (each amenity may set its own window) credits the fee; later, the fee stands unless the team credits it with a reason. The deposit is always credited on cancellation.
- A deposit is returned as a credit on the household's account once the team has checked the amenity; a part kept needs its reason.
- Nightly stays run from 3 PM to 11 AM. Day bookings hold whole calendar days. Hourly bookings run in half hours.
- Residents book from 24 hours to 90 days ahead (per amenity); the team may book inside the notice window.
- Only a current household can book. Guests use the same engine once the guest door is built.
- Amenity rentals are left out of site-charge and rent-roll figures; their income is reported on Amenities.
- Demonstration fees (clubhouse $25 an hour with a $150 deposit, guest suite $75 a night with a $100 deposit, storage $45 and RV and boat lot $60 a month) are demonstration values only; each property sets its own.

## Known limit

Converted Kingsbrook leases are still in draft, which the rent run does not bill, so a demonstration rental's later months are billed only once leases are active. The first, part month is billed at booking.
