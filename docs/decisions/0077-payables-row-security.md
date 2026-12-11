# 0077. Row-level security on vendor bank and payment records; dependency scanning in CI

Date: 2026-12-10
Status: accepted (QA findings M6 and M8, decision 0072; security posture under the owner's
standing "defense-grade security" direction of 2026-12-09).

## Context

The QA pass (decision 0072) found two gaps:

- **M6.** `payables.vendor_terms`, `vendor_bank`, `notice`, `payment`, `payment_bill` and
  `bill_line` had no row-level security. The application role could read every property's
  rows, and only each route's own check kept properties apart. `vault.bank_facts`, which
  runs with the vault's rights, answered for any bank token it was given.
- **M8.** CI ran no dependency vulnerability scan. The QA pass found four published
  advisories against the `cryptography` release then locked (fixed in decision 0072) only
  because it ran `pip-audit` by hand.

## Decision

1. **Each payables table follows the record it belongs to** (migration 0068), as
   `payables.ach_authorization` already did: a vendor's terms, bank accounts and notices are
   visible to the application role where the vendor is; a payment where its payment request
   is; a bill's lines and payment links where the bill is.
2. **The ledger writer keeps its full reach**, as on `close.task` and
   `payables.ach_authorization`, because it posts the books for every property.
3. **The vault's bank lookup checks its caller.** For the application role,
   `vault.bank_facts` answers only for a bank account on a vendor in the caller's team scope
   or on one of the signed-in contact's own vendors (`payables.my_vendors()`). The ledger
   writer is unchanged.
4. **CI fails on any known vulnerability** in the locked dependency set: `pip-audit --strict`
   runs over `uv export --frozen` on every pull request and every push to main.
5. **A test fails the build** if the application role, with no one signed in, can see any row
   of those six tables or read a bank account's facts.

## Consequences

A future payables table needs its own policy in the same pattern. A newly published
advisory against a locked dependency stops CI until the dependency is upgraded or the
advisory is shown not to apply and recorded here.
