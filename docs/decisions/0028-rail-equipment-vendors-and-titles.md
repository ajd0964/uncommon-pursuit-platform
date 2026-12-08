# 0028. The Portfolio rail, the equipment and vendor registers, Unit Inspections and Title Case

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner's review comments on the institutional mockups, 2026-12-07 and 2026-12-08:

- "where are washers and dryers listed?" and the rail "should list Properties, Owners, Assets (homes, washers, dryers, AC)";
- "sidebar should include residents, vendors, units";
- on the field walks screens, "should be titled unit inspections";
- "every title should be formatted as title case".

No equipment register and no vendor register existed. Work orders could already name a vendor as their assignee (migration 0012), but the vendor was only a party, with nothing the team needs to send it work.

Cohort trace: Yardi Breeze, AppFolio, Buildium and Entrata each keep a vendor list carrying insurance expiry, W-9 status and the work orders sent to the vendor, and each tracks appliances against the unit (public product pages, research pass of 2026-12-04). This decision closes that gap in the cohort.

## Decision

1. **The Portfolio rail** reads: Overview, Properties, Owners, Units, Residents, Vendors, Assets. Units opens the home site list and Residents opens the household list, both at the scope chosen in the top bar. The property section keeps Community and Open Balance.
2. **The equipment register** (migration 0025, `inventory.equipment`):
   - **What it covers.** Washers, dryers, air conditioners, furnaces, heat pumps, water heaters, appliances and pool plant.
   - **Where a piece sits.** At a home site or unit, or at a named place on the property such as "Clubhouse laundry". It is never at both.
   - **What it records.** Who owns it (the community or the resident), make, model, serial, install date and warranty.
   - **Retiring.** A piece is retired with a reason and never deleted.
   - **Service history.** A service request can name the piece it is about, which gives each piece its history.
   - **Where it shows.** On /team/assets, which also lists homes, and on each home site and request.
3. **The vendor register** (migration 0026, `service.vendor` and `service.vendor_property`):
   - **Identity.** A vendor is an organization party, so a work order can name it.
   - **What it records.** Trade, main phone and email, license, the date on its certificate of insurance, and whether a W-9 is on file.
   - **Properties.** It is registered at one property and may serve others.
   - **Retiring.** It is retired with a reason and never deleted.
   - **The page.** /team/vendors flags lapsed or missing insurance, insurance ending within 30 days, and a missing W-9. Each vendor shows the work orders it has been sent.
4. **Unit Inspections.** "Home site walks" is titled Unit Inspections wherever it is shown: the console rail, the page titles, field Today and the flashes. The field tab reads "Inspections" so it fits the phone tab bar. URLs and stored names (`service.walk`, `/field/walks`) are unchanged, so nothing already recorded moves.
5. **Title Case.** Every screen title is in Title Case: page titles, headings, card titles, rail items and record tabs. Small words (a, an, the, and, or, for, of, to, by, at, in, on, with, vs) stay lower case unless they come first. Buttons, labels, table headers and sentences keep sentence case.

## Rulings held for the owner's veto

- The URLs and data names of inspections stay as "walks". Only the titles change.
- The warranty "ending" window is 90 days. The insurance "ending" window is 30 days.
- A vendor with no insurance date on file counts as lapsed.
- The phone tab says "Inspections", not "Unit Inspections", to fit.
- What Title Case reaches is as set out in item 5.

## Consequences

- PR E (the site map) uses the Units list for its pins, and PR J (photo inspections and violations) builds on the renamed inspections.
- Vendor assignment from a request, vendor portal access and paying vendors wait for Payables (AP).
