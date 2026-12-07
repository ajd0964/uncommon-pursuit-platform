# 0012. Detail screens: community, home sites, households, statements and leases (MVP+)

Date: 2026-12-07. Status: proposed for the Kingsbrook MVP+, subject to the owner's veto.

## Why

The owner walked the MVP+ on Kingsbrook data on 2026-12-07 and found no detail screens:
the console showed lists and totals that could not be opened ("there are no detail data
screen"; "for community, residents, assets"; "need a UI/UX for each detail screen").
Traces: blueprint F03.10 (the team member workspace puts the person and the record one tap
from the next action; a cohort gap), decision 0011 (no dead ends, the fewest steps), and
the owner's design bar of 2026-12-06 (Apple-inspired restraint, institutional but modern,
mobile first).

## What

Every figure and row in the console now opens the record behind it.

- **Community** (`/team/community`): occupancy today with a bar, four figures that each
  open their own screen (open balance, monthly charges, deposits held, open requests),
  home sites by type, the largest open balances, lease counts by status, the books in
  three lines, and the trial balance (`/team/community/books`) from the journal.
- **Open balance** (`/team/balances`): the households' total, largest first, with a bar
  proportional to the largest, a breakdown by size, and the equation from the households'
  total to the ledger's resident receivables (credits and anything on the ledger but on no
  household named), so the console's figure always ties to the books.
- **Home sites** (`/team/sites`, `/team/sites/{id}`): every site with its household,
  monthly charges and balance; filters by occupied, open and site type. The site screen
  shows the household, the home as an asset of its own (maker, year, serial number, HUD
  labels, title, owner, placed since), the occupancy history as a timeline, requests, and
  a pager to the neighbouring sites.
- **Household** (`/team/residents/{id}`): a segmented control for Overview, Statement and
  Lease. Overview adds the people on the lease and their contact points, links to the home
  site, the lease and the filed documents, and the latest account lines. Statement is the
  ledger with a running balance, oldest posting to newest, with the balance carried over at
  conversion as a line of its own. Lease shows the terms, the signers and their signatures,
  the charge schedule including closed lines, moves and renewals, the term versions and
  the filed documents, each readable in the console with its SHA-256 fingerprint.
- **Resident portal**: the account history shows the balance carried over from before the
  portal, so the history explains the balance.
- **Vocabulary**: "home site" replaces "lot" across the console as well as the portal.

## How

- Every figure is read from the journal under the caller's row-level security; no
  figure is cached. A record outside the caller's scope is not found.
- No inline style or script (the CSP forbids both): bars are inline SVG sized by
  attribute; shared pieces are Jinja macros in `team/_ui.html`.
- The headline face is three CSS tokens (`--display`, `--display-weight`,
  `--display-tracking`); the owner's type ruling of the same day (decision 0013, Inter
  on every screen) is applied through them.
- The synthetic demonstration places invented homes on most sites so the home site screen
  can be shown whole. The Kingsbrook conversion imports no homes (Rent Manager's pull
  carries none), so on Kingsbrook data the screen says no home is on record yet.

## Rulings held for the owner's veto

- "Home site" in the team console too, not only the portal (canon vocabulary, one word
  everywhere). Ledger account names keep Rent Manager's wording ("Lot rent").
- Billing leaves the phone tab bar (still on the desktop rail, on Today and on Community)
  so five tabs fit a phone.
- Open-balance size bands ($5,000 and over, $1,000 to $4,999, $250 to $999, under $250)
  stand in for aging until charges carry due dates on the platform; the conversion
  brought balances as of November 30 without their age.
