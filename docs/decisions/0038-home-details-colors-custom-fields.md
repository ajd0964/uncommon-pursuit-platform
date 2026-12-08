# 0038. Every Rent Manager detail field has a home: homes, colors and custom fields

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner directed that every detail field in the company's Rent Manager
instance be present on the platform, and then that home details and colors, as Rent Manager
holds them, come first. Rent Manager stays a data source, never a design reference
(owner, 2026-12-06): this decision gives each field a place in the platform's own model and
shows it on the platform's own screens.

Trace: the owner's direction of 2026-12-08, and a schema-only inventory of the Kingsbrook
records read through the Rent Manager API on the operator's machine on 2026-12-08 (field
names, types and fill counts; no values left that machine). The inventory found 197 homes
among 427 assets, 240 asset user-defined fields, 85 unit user-defined fields and a company
list of 60 named colors. No cohort comparison was run for this decision.

## Decision

1. **The home's own particulars** (migration 0035, `inventory.home`): model, model number,
   date of manufacture, width and length, square feet, bedrooms, bathrooms and asset tag.
   A home's serial number may now be unrecorded; it was required, which would have forced
   invented serials for the homes Rent Manager holds without one.
2. **Each home's rooms, measured** (`inventory.home_room`). The unit type's rooms (decision
   0037) remain the model's standard plan; these are the home as it stands, shown on the home
   site screen with a link to the plan.
3. **Colors and finishes** (`inventory.home_finish`), one row per surface (siding, accent,
   shutters, roof, cabinets, countertops, backsplash, walls, trim, doors, ceilings, vinyl
   flooring, carpet, tile, window coverings), each with color, material, rating and count. A
   repaint supersedes the row and keeps the old one.
4. **Status history** on homes (`inventory.home_status`: condition, title, ownership) and on
   sites (`inventory.space_status`: readiness, classification). One dated row per status;
   the database refuses two at once on the same track.
5. **The site's own particulars**: square feet, bedrooms, bathrooms, lot length and width.
6. **Equipment** gains microwave, garbage disposal, smoke detector and carbon monoxide
   detector, and a color. Appliances recorded on a home in Rent Manager become equipment at
   its site, joined to the appliance asset already there when there is one.
7. **Color labels** (`governance.label`, `governance.label_assignment`): named colors the team
   applies to sites, households, vendors, owners and prospects. They show as a dot beside the
   name, so the color never carries meaning alone, on the site list, the home site and the
   household.
8. **Custom fields** (`governance.field_definition`, `governance.field_value`): a definition
   per record type, with a section, and a dated value per record. A value is superseded,
   never changed. Every Rent Manager field without a column of its own lands here, on the same
   record, under a section named for what it is about (Home Loan, Home Sale, Home Order,
   Manufacturer Invoice, Delivery and Set, Title, Marketing, Flood, the permit and inspection
   sections for sites). The home site screen shows them as collapsible groups.
9. **The importer** (`upp.conversion.home_detail`) reads the pull files named in its module
   and writes all of the above. `upp.conversion.rm_fields` is the one catalogue of where each
   Rent Manager field lands; the field map workbook is built from it.

## Rulings held for the owner's veto

- Rent Manager returns 0 for every empty number field, so a 0 is read as not recorded and
  left out. A Yes or No is kept.
- A file field records the file's name only; the file stays in Rent Manager until documents
  are carried over. The screen says "(in Rent Manager)".
- Free-text comments on homes and sites are carried. They describe homes, and they stay on
  the operator's machine with the rest of the MVP+ data.
- Home colors and finishes are words, as staff typed them; the platform does not guess a
  swatch for "Country Beige".
- Rent Manager's status names (06-ORDER, ROH) are carried as written; a platform vocabulary
  for readiness and condition is a later decision.
- Where two homes claim one site, the first is placed and the second is named in the run's
  report. Where a serial repeats, the second home's serial is left unrecorded and named.
- Assets that are neither homes nor equipment (land improvements, mortgage costs) wait for
  the fixed asset register.
