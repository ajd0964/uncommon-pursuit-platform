# 0072. Fixes from the first full test and QA pass

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner (2026-12-09): nothing deploys until the entire system has been tested and put
through a QA process, and nothing deploys without his sign-off. The first full pass ran on
main at merge 9f191de (PR 80): the suite, a browser crawl of every door as five roles on
desktop and phone with an accessibility scan, browser journeys, a dependency audit, a
static scan, a cold authorization review and the 100,000-unit benchmark. Its report is
filed in the project as `qa/PlatformQAReport_2026-12-09_v01.md`. This record covers the
defects fixed in code; the rest are in the report.

## Decision

1. **A payment is returned only through its own payment request.** `return_payment` takes
   the request the route checked and refuses a payment from any other. `payables.payment`
   has no row-level security, so the lookup alone reached every property's payments.
2. **A close task is acted on only through its own close.** Prepare, sign off, return, not
   applicable and explain now check that the task belongs to the close in the address, as
   the bank-match and proposal steps already did. The ledger role's policy on `close.task`
   is open, so the check is the application's.
3. **A property pays vendors only from its own open operating account.** The payables
   settings refuse any other funding account, so a posted form cannot point a property's
   payments at another entity's bank account in the books.
4. **Survey responses are guarded by the surveys feature** (`insight.surveys`), like the
   survey pages they belong to.
5. **Every built feature's link opens a page.** Seven catalog routes named pages that do not
   exist (`/team/renewals`, `/team/admin/people`, `/team/bank-reconciliation`,
   `/team/activity`, `/team/payables/vendors`, `/team/ledger/entries`, `/account/reach`), so
   the Experience Delivery page and the dashboard sent readers to an error. How We Reach You
   now opens the Account page at that section; the other six features have no page of
   their own yet and are shown by name without a link. A test fails the build if a live
   or partly built feature names a route the app does not answer.
6. **The Twilio call notice checks the URL Twilio signed**, query string included, so the
   notice is not refused once `UPP_PUBLIC_URL` is set.
7. **cryptography 50.0.2** (was 46.0.7): the wheels before 48.0.1 carry an OpenSSL with a
   published vulnerability (GHSA-537c-gmf6-5ccf), and three further advisories are fixed by
   49 and 50.
8. **Accessibility.** Every scrolling table can be reached and scrolled from the keyboard,
   with a visible focus ring; the top search is named so the page's own search is told
   apart from it.
9. **The scale benchmark's targets match decision 0070** (30 minutes for the rent run, 15
   for the night audit, 10 seconds for a close, 1.5 seconds per page at one community and 3
   at portfolio scope). The code had carried looser figures.

## Rulings held for the owner's veto

- The six features without a page show their name without a link until their page is built.
- Scrolling tables take a keyboard stop each, which is how WCAG 2.1.1 is met for them.
