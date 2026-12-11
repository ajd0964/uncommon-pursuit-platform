# 0078. Ara's testing notes: confirmation, sidebar hierarchy, uniform dimensions, vendor contacts, views

Date: 2026-12-11. Status: proposed (merge on Ara's card). Migration 0071.

## Context

Ara tested the Mac copy on 2026-12-10 and left nine notes; on 2026-12-11 Ara widened note 5
to "confirm uniformity in dimension and application of UI/UX elements throughout the
system". A check of main at 60bac09 found: only 6 of 33 templates with destructive actions
asked before acting and there was no shared dialog; many registers had their add form at
the foot of the page with no button in the page head; the sidebar carried a section named
for the property in view and nested only two levels; the community breadcrumb named the
asset class; buttons came in 22, 26, 30, 34, 36, 44 and 52px; the stylesheets used 31
different font sizes and 21 different radii; vendors had no address, fax or contact; Text
on a vendor opened the phone's own messaging app; no register could save a filter.

## Decisions

1. **Nothing is added, changed or removed without a confirmation (note 2).** Every console
   form that posts includes `team/_csrf.html`, which now carries a hidden `_confirm` mark.
   With script, `console.js` stops the submit and asks in a dialog named for the form's own
   button; Confirm sends the form with `_confirmed=1`. Without script, or if the dialog is
   bypassed, the `ConfirmFirst` middleware (`upp.web.confirm`) answers the post itself with a
   confirmation page that carries every field forward. The rule therefore holds on the
   server. A post without the mark (the API, the vendor door, a question on Ask) passes
   through; a post from another site passes through so the route refuses it as before. A
   form with a file attached cannot carry the file and asks the person to go back and
   confirm there. A test fails if a console form posts without the mark.
2. **Every register has its Add in the page head (notes 2, 3).** Service, Unit Inspections,
   Calls, Maintenance, Front Desk, Signatures, Broadcasts, Payment Requests, Surveys, Polls,
   Roles, API Access, Currency and Closing Periods gained a head button, each behind the
   Add right. Edit screens for vendors, equipment, parts and maintenance templates gained a
   Delete card (retired with a reason, never erased; Delete right, decision 0074); parts and
   templates gained their retire routes. Every button label is in Title Case.
3. **Sidebar by function, never by property, to any depth (notes 1, 9).** Sections: The
   Uncommon Pursuit, Operate, Property, Marketing, Communications, Accounting, Portfolio,
   Insight, Administration. Property reads Properties > Units > Assets > Homes, Residents and
   starts open. Accounting reads General Ledger (Journal Entries, Chart Of Accounts, Trial
   Balance), Accounts Payable, Accounts Receivable (Billing, Card Payments > Onboarding),
   Closing Periods, Currency. The rail is data (`upp.web.rail.TREE`) drawn by one recursive
   macro.
4. **Call, Email and Text inside the platform (note 6).** A Text page (`/team/texts`) lists
   every text in and out and sends a new one to anyone on a current lease or any vendor,
   through the same path as the household record (opt-outs, STOP, Fair Housing wording,
   provider). Every `sms:` link in the console now opens it. Without provider keys a text is
   logged, not sent, as before.
5. **No asset class in the breadcrumb (note 4):** Portfolio / Properties / the property.
6. **One set of dimensions for every door (note 5, widened).** `upp.css :root` defines an
   eleven-step type scale (`--fs-2xs` 10.5px to `--fs-5xl` 44px), five radii (`--r-xs` 2px
   marks, `--r-sm` 4px controls, `--r-md` 6px cards, `--r-lg` 8px dialogs and sheets,
   `--r-pill`), and three control heights: `--control-desk` 32px for the console,
   `--control-touch` 44px for the resident portal and the console on a phone (WCAG 2.5.5),
   `--control-field` 48px for Field Mode (gloves and sun, decision 0021). Every font size,
   radius and control height in the three stylesheets is now one of these.
   `tests/test_design_tokens.py` fails on a literal written anywhere else, on a button
   variant outside the shared set, and on an inline style. Eight list screens that still
   used the older page head and filter bar now draw the same ones as every other register.
   The color-label class was renamed `.clbl`; as `.lbl` it had boxed every Field Mode
   section label.
7. **Vendor contact record (note 7).** `service.vendor` gains mailing address (state or
   province from a list of US states, Canadian provinces and Mexican states; country from a
   list), fax, after-hours phone and primary contact (name, title, phone, email), on the add
   form, the edit screen and the vendor page.
8. **Views and filters on every register (note 8).** `upp.web.views` gives each module its
   standard views (Residents: Owing, Owing Over $500, In Credit, Open Requests, Notice
   Given, In Eviction; Vendors: Open Work, Insurance Lapsed, No Insurance, W-9 Missing, No
   Address; Units: Vacant, Occupied, Owing, Vacant Lot; Prospects: Unassigned, Never
   Contacted, Touring, Applied; Service: Past The Clock, Unassigned, Waiting On A Response),
   conditions the person adds (field, test, value, from lists), and saved views in
   `ui.saved_view`, private or shared with the team. A view is a query string over rows the
   screen already reads under row-level security, so it can never show more than the
   caller may see.
9. **KPI tiles at 1280px.** Eight tiles draw as two rows of four below a 1500px window;
   labels wrap between words, never inside one.

## Rulings held for Ara's veto

- Confirmation covers every console post, not only add, edit and delete, because sending,
  approving and posting also change the record. Ask (a question) and Sign Out do not ask.
- Red stays for negative figures only (decision 0015); a destructive confirmation uses the
  plum button and says in words that the record leaves use.
- Field Mode keeps 48px controls (decision 0021) rather than the 44px touch height.
- Residents sit under Assets in the Property hierarchy as Ara wrote it.
- Reviews are the public's words and are not deletable. Entities, properties, homes and
  ledger accounts have no retire column yet; their Delete waits on its own migration.

## Not in this change

Website and MLS (Ara's Marketing > Website, MLS) are not built; the Marketing section holds
Prospects, Reviews and Market Comparables until they are.
