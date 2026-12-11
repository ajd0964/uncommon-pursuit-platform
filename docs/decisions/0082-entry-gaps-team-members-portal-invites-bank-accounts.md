# 0082. Entry gaps: team members, resident portal invitations, bank accounts, mailboxes

Date: 2026-12-11. Status: proposed (merge on Ara's card). Migration 0073.

## Context

Ara asked (2026-12-11) to go through entering a new item of every type into the system. A
browser walkthrough on main at 97f2098 entered one of every record through the console's
own forms, for a new property of each asset class (report:
`qa/EntryWalkthroughReport_2026-12-11_v01.md` in the project files). Most records entered,
listed and edited cleanly. Four could not be entered from anywhere, and each one blocks a new
property from running:

- No screen added a team member, gave a role at a property, or made a team sign-in. The
  catalog carried Team Members And Access as partial with no route. Row-level security for
  it (migration 0037) was already written, but nothing used it. A new property was reachable
  only by the Principal who opened it.
- A newly drafted lease could be sent for signature, but the resident had no way to get a
  portal sign-in, so the lease could never be signed and never billed.
- A property opened in the console had books and no `ledger.bank_account`. The Record A
  Payment form needs one, so no payment, deposit or reconciliation was possible.
- No screen wrote `comms.mailbox`, so a new community could not send email.

## Decisions

1. **Sign-in by invitation on every door.** `identity.invitation` opens to the resident and
   team doors (migration 0073), beside the vendor door (decision 0066).
   `upp.identity.invite.invite` makes the account with no password and emails a one-time
   link, good for seven days. Only the token's SHA-256 is kept, and the record of the email
   keeps the words without the link. The vendor portal's welcome pages serve every door,
   with words for each. The team cannot read password hashes (decision 0004), so a sign-in
   counts as set up once it has been used or an invitation to it was accepted.
2. **Team Members And Access** (`/team/admin/people`, feature `admin.people`, now live).
   Add makes the person, gives them the team role at each property chosen (what row-level
   security reads) and the chosen role's rights there (what the console reads), then sends
   the invitation. The same screen gives another role or property, sends a new link, and
   ends an assignment on the day; End needs Delete. The team role at a property ends with
   the last assignment there. Nobody ends their own access.
3. **Invite To The Resident Portal** on People On The Household, for each person with an
   email and no sign-in, and Send A New Portal Link while unused. A company has no sign-in:
   the people who act for it are added and invited.
4. **Bank Accounts** (`/team/ledger/banks`, feature `acct.bank_rec`, now routed). Add puts a
   property's account on the register: what it is for, the bank, the last four digits and
   the opening day. Each has its own cash account in the chart. The first operating account
   takes Operating Bank and the first trust account takes Trust Bank. Any further account
   gets a cash account of its own name. A security deposit account is always held in trust.
   The ledger's own writer writes it, after the team door has checked the right and the
   property.
5. **A community's mailbox** is set up from the Email page when the property in view has
   none.
6. **Smaller fixes found on the way.** The lease document is titled by kind (Home Site Lease,
   Residential Lease, Commercial Lease, Seasonal Stay Agreement), and its premises paragraph
   names the unit. A company lessee's name prints. Sending a lease that cannot be sent says
   why. The unit page's Book A Stay preselects the room. Two flash keys shared with other
   screens are renamed (`merchant_owner_added`, `more_details_saved`). Equipment takes its
   unit from a dropdown, as do package Held At, assistance animal kind and currency rate
   source (standing rule: a dropdown wherever one can replace free text).

## Rulings held for Ara's veto

- A role is given per property; portfolio reach is every property ticked.
- The resident invitation adds no access role: the resident door reads the person's own
  household, as before.
- A company's lease is signed by a person added to the household and invited, acting for
  the company. The signature evidence naming the company is not built yet.
- Bank accounts are added and listed. Closing one waits for a Delete right on the feature.

## Not done here (flagged to the GAAP thread)

Ancillary charges (pet, parking) bill to the rent account, because the list offers no
ancillary income account. A stay posts to Resident Receivables, not Guest Ledger. An opening
parts count credits Owner Equity. Two late-fee accounts have confusable names. Add Account
defaults Type to the first option. A lease's deposit is never billed or received.
