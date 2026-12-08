# 0041. The front desk: packages, guests and the shift log

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for every Elevated Living and every HappiNest feature to be built into the platform. The teardown and coverage map (project files `research/resident-apps/ElevatedLivingHappiNestTeardown_2026-12-08_v01.md` and `architecture/ElevatedLivingHappiNestCoverage_2026-12-08_v01.md`) found packages, visitors and the front desk log unbuilt. This is the first PR of that queue.

Trace: register v04 F06.09 (package logging with notification within 30 minutes and a 48-hour unclaimed follow-up; visitor pre-registration and announcement); D02 v157 §06 (Package delivery notification within 30 minutes of receipt; the daily log of visitor entries, decision events and anything the next shift must know); D02 v157 §18 (package and visitor management are resident-facing functions); D16 v80 (Package Management: instant notification, delivery to the door, 48-hour follow-up; Visitor Management: pre-register guests, real-time announcement; the Register examples "A package arrived for you. Would you like us to bring it up?" and "Sarah Mitchell is here to see you."; package arrivals and visitor announcements are among the few messages the app may send). Cohort: ElevateOS Packages, Visitors & Guests and Front Desk pages, read 2026-12-08.

## Decision

1. **Schema `frontdesk`** (migration 0035): `package`, `guest_pass`, `visit`, `shift_entry`. A package, pass or visit is never deleted. How a package arrived never changes, each time recorded on it (told, followed up, asked to the door) is set once, and once it leaves the desk it is closed for good. A pass is withdrawn, never edited. The shift log is append-only.
2. **Packages.** The desk logs a package for a household with carrier, tracking, where it is held and whether it is perishable, and everyone on the lease is told at once by text, or email where they have no mobile number, through the platform's messaging (decision 0032) for the account purpose, so each person's own choices hold. The desk sees each package's age, flags one not told within 30 minutes, offers the 48-hour follow-up, and closes it as picked up (with the name of who collected it), delivered to the door, or returned. The figures show how many households were told on time over 30 days.
3. **Guests.** The household (in the portal) or the team registers a guest for a run of days, optionally only on some weekdays, and gets a six-digit code. The desk checks a guest in by code or as a walk-up, the household is told "<name> is here to see you.", and the arrival goes on the shift log. Checking out closes the visit.
4. **Screens.** A Front Desk entry under Operate in the console rail, with a count of packages waiting, opens three tabs: Packages, Guests, Shift Log. Every household shown carries Call, Text and Email. In the portal, a Packages tab shows what is waiting and where, with Bring It to My Home, and the household's guest passes, codes and recent visits.
5. **Access.** The team works within its property scope. A resident reads only their own household's packages, passes and visits, registers and withdraws their own passes, and asks for door delivery through `frontdesk.ask_delivery`, the one change they can make to a package. The shift log is the team's alone.

## Rulings held for the owner's veto

- A household is told by text first, then email; a phone call is not placed automatically.
- The desk may log a package without telling the household yet (for example, a gift); the 30-minute flag still runs.
- A guest pass runs a year at most; codes are six digits, unique per property.
- The shift log shows the last 3 days; older entries stay on the record.

## Not in this PR

Package lockers and package rooms with access codes, carrier label scanning, keyless guest entry and intercoms need an access-control rail (coverage map PR 11, an outside dependency for the owner to choose). Incident reports with tiers, notifications and after-action reviews belong to register F06.12 and come later.
