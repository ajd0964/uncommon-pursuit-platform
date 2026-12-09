# 0063. Vendor portal: vendors set up direct deposit themselves

Date: 2026-12-09
Status: Accepted (rulings held for the owner's veto)

## Context

The owner (2026-12-09): "vendor portal allows the vendor to setup automatic/electronic payment with our payment approval so we dont have to write a check". Accounts payable (decision 0050) already pays by direct ACH from a verified vendor bank account, but only the office could put an account on file, and the vendor door in the access catalog was planned, not built. The office keying a vendor's bank details from a form is the step that invites both errors and payment-redirection fraud; letting the vendor enter them directly, while the office keeps the confirmation, removes the keying and keeps the control.

The owner (2026-12-09): every feature is built by us. The portal, its sign-in and its authorization record are all our own; the only outside connection is the bank that originates the ACH.

## Decision

1. **The vendor door.** `/vendor` shows the vendor how it is paid, each open invoice with its stage in plain words (Received, Approved, Scheduled for payment, Payment sent, Paid, On hold with the reason and date), and the payments sent with their ACH trace. `/vendor/direct-deposit` puts a bank account on file. Every read goes through `payables.my_vendors()` and `payables.portal_*()`, SECURITY DEFINER functions that answer only for the signed-in person's own vendor; under that person's session, row-level security shows no payables row directly.
2. **Who acts for a vendor.** `service.vendor_contact` names the people, and whether each manages payments. Only a contact who manages payments can set up direct deposit. Ending a contact disables the sign-in.
3. **Invitation.** The team invites a contact from the vendor's Terms And Bank page. The person gets a one-time link, open seven days, to set a password (12 characters at least) and an authenticator. Only the SHA-256 of the link is kept, and the email is recorded without it. Vendor accounts require the authenticator code at every sign-in, because the portal holds bank details.
4. **The account.** It goes into the vault exactly as one the office enters (decision 0050): sealed, shown by its last four digits, source "The vendor portal". The vendor is told at the email on the register, so a change it did not ask for is caught.
5. **The authorization.** The contact agrees to an ACH credit authorization, which also covers correcting a payment made in error. The words they agreed to are kept with the account, with a version and the time (`payables.ach_authorization`, append-only).
6. **Our control is unchanged.** A person on our team confirms every portal account by calling the number already on the vendor register. The account then waits 72 hours. Every payment is still requested by one person and approved by another. The AP page lists the accounts waiting for a call.
7. **Access catalog.** `vendor.payments` is live (View, Edit) on the vendor door. `acct.vendor_portal` (View, Add, Delete = end the contact) is new: the property manager holds VAD and the bookkeeper VA.

## Rulings held for the owner's veto

- Vendor portal accounts require the authenticator code at every sign-in.
- The invitation link is open seven days; a password is at least 12 characters.
- A contact who does not manage payments sees invoices and payments but cannot change the bank account.
- The wording of the authorization (version 2026-12-09) needs counsel review before the first real vendor agrees to it. This does not slow the build.

## Not yet built

- Vendors submitting invoices, W-9s and insurance certificates through the portal (`vendor.invoices`, `vendor.compliance`).
- Work orders and bids in the vendor door.
- Self-service password reset (today the team sends a new invitation).
