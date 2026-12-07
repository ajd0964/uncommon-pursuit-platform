# 0010. Kingsbrook conversion from Rent Manager (MVP+)

Date: 2026-12-06. Status: accepted for the Kingsbrook MVP+, subject to the owner's veto.

## Scope

The owner set the Kingsbrook pilot as an MVP+ on real data that will not be used live
(2026-12-06). There is no cutover from Rent Manager, so the parallel run of decision 0009 is
a demonstration, not a gate, and the second stage of D16 authorization is not needed.
Source-data gaps in Rent Manager are recorded as known differences and not pursued.

## What converts

`upp.conversion` reads a month-end pull of read-only Rent Manager API responses saved on
the operator's machine. Rent Manager is a data source only, never a design reference.

- Every unit becomes a lot under its Rent Manager unit type as a space category (233 at
  Kingsbrook, the count of record).
- Every current resident becomes a person and a lot lease from the move-in date, month to
  month, holding the lot on the one calendar. Recurring charges from the rent roll become
  the lease's charge schedule. Concessions (negative recurring charges) are not scheduled,
  since a schedule holds positive charges; they are counted in the run's report.
- A former resident with a balance at the month end gets a record that carries the
  balance and holds no lot.
- Residents enter under a pseudonym built from Rent Manager's display id. Names,
  addresses, contact details and dates of birth are never read from the pull.
- The books are the standard chart plus each Rent Manager GL account it lacks, named by
  reference and name. Seven Rent Manager accounts map to standard accounts.
- Opening balances post as of the month end against a conversion clearing account that
  nets to zero: each resident's receivable (from the aged receivables report) and deposit
  held (from the security deposit report) on their lease, then every other trial balance
  account.

## Known differences are posted, never absorbed

Where Rent Manager's GL disagrees with its own per-resident reports, the per-resident
figures go to each lease and the remainder posts once with no lease, named in the
conversion's report. At Kingsbrook on 2026-11-30: receivables $1,100.25 in the GL beyond
the aged receivables report, and deposits $244.42 in the GL beyond the security deposit
report. The ten deposits recorded without a lot ($5,698.50) belong to current residents
and are carried on their leases. The deposit report's summary count of 236 units is that
report's own arithmetic and is not used.

## Leases stay draft

The platform activates a lease only when every lessee has signed its current terms over a
filed document. Converted leases have no signature on the platform, and recording one
would assert a signing that did not happen here, so they are imported as drafts. The rent
run bills active leases only. Activating converted leases, if the owner wants the rent run
on them, needs a conversion attestation the canon does not yet define.

## Not converted

Security deposit trust-account records (Rent Manager holds no separate trust bank account
in the GL), lease end dates, transaction history before the month end, and work orders.

## Addendum, 2026-12-07: the property's own particulars

The first pull read the property record alone, which holds no street address, phone, year
built or acreage. Rent Manager keeps those behind embeds and user-defined fields. The pull
now also saves `property1_detail.json`: `GET /Properties/1` with the embeds
`Addresses.AddressType`, `PhoneNumbers.PhoneNumberType`, `UserDefinedValues` and
`PropertyAmenities`, and `GET /Amenities` for the names behind amenity ids. The API rejects
the embed names `Amenities`, `Owners`, `PropertyAddresses` and
`UserDefinedValues.UserDefinedField`. The pull itself runs on the operator's machine and is
not in this repository.

`upp.conversion.property_detail` carries onto the community profile (decision 0014): the
primary address (not the billing address), the office phone, the website (https only), the
year constructed as the year opened, the acreage, the marketing description verbatim, and
the property amenities in source order, less the tags that tell a resident nothing
(Environment, Schools, Location). The conversion applies it when the file is in the pull;
`python -m upp.conversion.property_detail --shortcode <code> --file <path>` applies it to a
property already converted.

Left unset: how water, sewer, electric, gas and trash are billed, and whether the community
is age-qualified. Rent Manager's Water and Sewer fields say "Municipal", which names the
provider, not who bills the resident.

User-defined fields with no home on the platform yet: county, school district, parcel
number, cross street, office hours, leasing contact (email and phone), utility multipliers
and the water debt fee. The primary owner is not converted; ownership stays on its empty
state until the owner entity is set up deliberately.
