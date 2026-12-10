# 0076. Data entry for every record, in every asset class

Date: 2026-12-10
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-10 the owner said testing waits until every record type has its list, detail,
create and edit screens in the team console. That applies to all four asset classes
(manufactured housing, multifamily, mixed use and hospitality). Each screen must carry at
least every field Rent Manager carries. The owner gave three further rules:

- "This is a product to be used for all asset classes."
- "Whenever a drop down can be implemented instead of freeform entry it should be done."
- The product's goal is to replace Rent Manager, Yardi, Entrata, Propertyware, Buildium and
  AppFolio, and to beat them "by a wide margin, not just a little better".

This decision traces to three sources: the owner's direction; the Rent Manager field map v02
(decision 0075 and its workbook); and the master field list v01 (2026-12-10). The master
list merges Rent Manager's fields with public field names from the cohort. Register
functions are named on each screen's module.

## Decision

1. **Entities and properties of every asset class.** An entity is added with its shortcode
   and kind. A property is opened with its address, its asset class and its books on the
   standard chart, through `entity.open_property`. The opener holds the same roles at the
   new property as at their existing ones, one row per role. The state or province is
   chosen from a list (`REGION_OPTIONS`), never typed. Rent accounts for each class join
   the standard chart: Residential rent, Commercial base rent and Seasonal rent.
2. **Units and unit types for every class.** These are home sites, apartments, suites,
   rooms, cottages and RV sites. Each takes its occupancy modes, and a lease type is offered
   only for a unit that permits it.
3. **Homes** (from PR 43, decision 0075) have their own register with these screens: list,
   add, detail and edit; place on a site and move off it; rooms; colors and finishes; and
   status. Moving a home off its site is an edit, not a delete, because the placement's
   history stays.
4. **Households and leases of every kind.** One New Lease form takes the following: a
   vacant unit; up to three lessees, each a person or a company; occupants; the term
   (chosen from a list); rent and due day; a deposit; and extra charges. A deposit above the
   jurisdiction's cap is refused when the lease is drafted, not only when the money is
   received. A draft's terms and charges change in place. Once a lease is signed, a charge
   changes from a date and the line it replaces stays on record. People are added or
   removed by date. A lessee leaves only by an amendment.
5. **Stays.** A reservation holds one room for its nights only, so the next guest can
   arrive the day the last one leaves. A stay is booked, then checked in (without a
   signature or a move-in punch list), then checked out, or it is cancelled. A booked
   stay's room, dates and rate change in place. Until the nightly audit is built, the nights
   stayed post to Rooms revenue at check-out as one charge.
6. **Prospects.** The register follows each prospect through these stages: new, contacted,
   touring, applied, leased and lost. Each prospect has a contact log that is append-only
   and records who logged each entry. A prospect who is lost has a reason chosen from a
   list. "Draft Their Lease" carries the prospect into the New Lease form as the same person
   on the register. The Fair Housing guard reads a prospect's notes and log before they are
   saved.
7. **General ledger.** A manual compound journal entry posts only when its debits equal its
   credits. A posted entry is reversed by an equal and opposite entry, never edited, and
   reversing needs the Delete right. The chart of accounts takes new accounts of any of the
   ledger's types. A team's own accounts can be renamed. A standard account, or one a lease
   bills to, keeps its name, because postings find it by that name.
8. **Edit screens for records that had only an add form**: vendors, equipment, parts and a
   property's own maintenance templates. The shared library's templates stay as their
   sources wrote them.
9. **More Details on every record.** Fields without a column are entered on the record's
   More Details page, grouped into sections, from a list wherever a list exists. File fields
   hold real uploads. Values are superseded, never edited, so each value's history stays.
   The standard set holds 505 fields: 310 from Rent Manager (field map v02) and 195 from the
   master field list. Administrators add their own fields in the Custom Fields register.
10. **The master field list's 1,521 Entry Screen Adds** each have a disposition, recorded
    in `MasterFieldAddsDisposition_2026-12-10_v01.tsv`:
    - 195 are added.
    - 6 are folded into fields already carried.
    - The rest are left out for a reason recorded on each row. Some are carried by a
      transaction register (charges, payments, payables). Some wait for a register not yet
      built (budgets, investor capital, utility billing). Some are listing fields that wait
      for Marketing. Others are derived, are system or banking detail, are held in the vault
      only, or are never fields under fair housing.
    - Association management is left out because it is not one of the four asset classes.
11. **Sidebar.** The sidebar adds Entities, Homes, Prospects, Stays, Journal Entries, Chart Of
    Accounts and Custom Fields, each gated by its catalog feature.

## Rulings held for the owner's veto

- The home status lists, and moving a home off its site being an edit rather than a delete.
- A stay posts its nights at check-out until the nightly audit exists.
- A stay is cancelled only while booked. An in-house stay checks out.
- Lost reasons: chose another community; price; timing; no unit available that fit; did not
  meet the published criteria; stopped responding; other.
- Charge codes and their default accounts. A pet, water, trash, parking, storage or other
  charge bills to the lease's own rent account unless another account is chosen.
- Standard accounts keep their names.
- A demo principal login, `principal@kingsbrook.example`, exercises screens that need
  administrator rights.
- Hospitality fields in the master list wait for the hospitality phase, as that list marks
  them.

## Not in this decision

- The violations register (code stage colors) and utility meters and readings are follow-up
  builds.
- Screening, autopay and marketing listings are carried by their own builds.
