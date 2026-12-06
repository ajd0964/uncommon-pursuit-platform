# 0011. The doors: team console, resident portal and lease signing (MVP+)

Date: 2026-12-06. Status: accepted for the Kingsbrook MVP+, subject to the owner's veto.

## Why

The engine on main (decisions 0004 to 0010) had no screen. These are the first doors to
it: a console for the community team, a portal for residents, and a signing flow that
activates the converted draft leases so the rent run bills them. Traces: blueprint F03.10
(team member workspace that surfaces the next action, the person and the standard for the
moment; a cohort gap), F03.04 (resident portal), F04.03 (e-lease and e-signature), F01.11
and D16 (two taps to pay or to request service), D04 (a portal task in under 60 seconds),
D03 Moment Two (a call and an email the day a lease is signed). Rent Manager is not a
reference for any of it.

## Stack

- **FastAPI with server-rendered Jinja2 pages, no JavaScript framework.** Every page works
  without script. Fewer moving parts, fast first paint on a phone, nothing to hydrate,
  and the pages read the same rows the tests do. A client framework can be added per
  screen later if a screen earns it.
- **Each request is one database transaction** as `upp_app` with the session token set,
  so row-level security from decision 0004 decides what a caller sees. The web layer adds
  no second permission model.
- **Writes that need the ledger engine** (the rent run, recording a payment) run on the
  owner's engine only after the caller's scope is confirmed under row-level security in
  the same request.
- **Security.** Session in an HttpOnly, SameSite=Lax cookie (Secure in production);
  CSRF token is an HMAC of the session token under `UPP_WEB_SECRET` and every form also
  checks Origin; production refuses to start on the development secret. Content Security
  Policy `default-src 'self'` with no inline style or script (utility classes instead),
  plus nosniff, a strict referrer policy, COOP, no-store and HSTS in production.
- **Fonts self-hosted** (woff2, SIL Open Font License files shipped beside them). No
  third-party request from any page.

## Design

From the canon (D16 v80, D14 v64, D15 v80, read 2026-12-06) and the owner's direction
(2026-12-06: amazing, mobile first, extremely intuitive, Apple-inspired restraint,
institutional but modern, the fewest steps):

- Soft Cream background, never white; Noir Marble text; one Burnished Brass action per
  screen with Noir text (7.22:1); no red error states, guidance in Aged Bronze tones;
  no spinners (pages arrive whole from the server, so there is no loading state); the
  only motion is a short fade on arrival, off under reduced motion; phone tab bar,
  desktop side rail.
- **Departure from D14 v64, by the owner's direction (2026-12-06, option C):** Playfair
  Display headlines with Inter for the interface. D14 calls for serif only.
- **Ruling held for the owner's veto:** small labels are Cool Slate, not Aged Bronze.
  Aged Bronze on Soft Cream is 4.19:1 and fails WCAG 2.1 AA for small text; Cool Slate is
  4.78:1. Warm Gray (2.84:1) is used for rules only.
- Vocabulary per D15: resident, home site, service request, open balance; no "tenant",
  "work order", "past due", "management" or exclamation points on any resident screen. A
  test reads every resident page for these words. "Lot" appears only on team screens.
- Ledger account names never reach a resident (charge labels map them).

## The flows

- **Team, Today:** the Standard of the Day, urgent requests by clock, welcome calls and
  emails owed (Moment Two window held at 7 days; ruling for veto), drafts with one Send
  all, and the counts that matter. Residents, a resident's page (send lease, record a
  payment, report for them, mark the welcome), requests (respond, resolve), billing (run
  the month for every property in scope; idempotent).
- **Resident:** home shows the one thing due (a lease to sign, a balance, an answer);
  pay is two taps from home; a service request is chosen from four plain kinds and the
  team's answer comes back to the home screen; account; the lease, printable.
- **Signing:** the lease is rendered from the terms on record, filed as a document with
  its SHA-256, and sent. The resident reads it in full, consents to electronic records,
  and types their name; the signature binds to the digest they were shown. When every
  lessee has signed, the lease becomes active and the next rent run bills it.

## Limits of the MVP+, stated

- **The lease is a specimen** of the terms on record, labelled as not a legal instrument.
  Counsel supplies the Michigan home site lease before any real signing.
- **E-signature evidence and the electronic-records disclosure need counsel review**
  before a real resident signs (decision 0006 already holds this).
- **Payments are demonstration only** and move no money; the card and ACH rail needs its
  own D16 §03 evaluation and the Principal's authorization.
- **Demo accounts have no second factor;** the TOTP enrolment screen is not built yet.
- **Document bytes live in the database** (`governance.document_content`, digest checked
  on insert, append-only) until object storage arrives with deployment (E06).
- **No photography yet.** D16 is photography-led; the Kingsbrook photography is the
  owner's to supply.
- All data in the repository is synthetic (`python -m upp.web.demo`). Real residents stay
  pseudonymous on the operator's machine.

## Also fixed

`use_books` now loads every account of the entity by its own name, so the rent run works
on converted books whose accounts are not in the standard chart.
