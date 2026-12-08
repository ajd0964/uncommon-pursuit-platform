# 0050. Accounts payable and vendor payments by ACH or a payables network

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-08: "vendor payments through electronic ACH or service like AVID Pay", and then the process every invoice follows: "receipt of invoice > approval of invoice > entry of invoice > request for payment > approval of payment > payment issued > invoice marked paid."

Accounts payable did not exist. Purchase orders (decision 0049) leave matched invoices waiting for it, and the vendor register (decision 0028) holds the vendors. The platform keeps its own general ledger, so payables post into it; no outside ledger.

Canon trace, read on the canon folder 2026-12-08:

- D07 v68 §06, Communication Standards: "Invoice processing: Invoices acknowledged within 48 hours. Payment within agreed terms: TIR's internal target is net-30 or faster."
- D07 v68 §06, Payment as a Standard: "Payment is prompt, accurate, and respectful ... If a payment will be delayed, the vendor is told proactively, with an explanation and a specific timeline." §01: "Payments are made within the agreed terms, without requiring the vendor to ask."
- D07 v68 §12, Measurement: "Invoice payment timeline: 100% within agreed terms; 90% within net-30."
- D07 v68 §13, Conflict of Interest: a conflicted team member's "involvement in oversight or payment must be modified."
- D17 v94 §11, Financial Operations: "Spending above the General Manager's authority requires the Principal's approval"; "All invoices route to the central accounting lead the same day received"; a vendor asking about payment is connected to accounting and followed up.
- D02 v157 §06, The Authority Principle: General Manager $500 (governance standard `authority.general_manager`).
- D16 v80 §03: each connected rail needs its own technology selection evaluation, authorized by the Principal.

Cohort trace: register v04 F05.02 (accounts payable), F05.07 (payments origination, vendor payments included), F07.01. PM matrix ACC03, AP automation, offered by 12 of 14 operating platforms; the payables network named in the ask is integrated by Rent Manager (AvidPay and AvidInvoice), MRI (Vendor Pay powered by AvidXchange) and ResMan (AvidXchange API, May 2022). Gap to own (matrix "Gaps to Own" 12): the vendor as a partner, not a payee, with payment status visible; no cohort source evidences the D07 commitments (acknowledgment in 48 hours, a delay told before the date) built into the payables flow.

Public sources for the rails, read 2026-12-08: Nacha ACH developer guide, ACH File Details (record layouts); Nacha, "New Nacha Risk Management Rules Now in Effect" (fraud monitoring phase 1 from March 20, 2026, phase 2 in June 2026 for every non-consumer originator regardless of volume); Nacha, "Tips for Originators to Comply with 2026 Risk Management Rules" (confirm a changed account through contact details already held, out of band); Shelby Systems help, "AvidPay Integration in Shelby Financials" (updated October 27, 2026: the accounting system posts and sends payments to AvidPay by API or file). AvidXchange's own API is not public. No contact with AvidXchange or any bank has been made (owner, 2026-12-08: no vendor outreach until the build is complete and deployed).

## Decision

1. **Seven stages, in order, each recorded with who and when** (`payables.bill`, `payables.run`):
   1. Receipt of invoice: logged and acknowledged to the vendor by email at once; due by the vendor's terms (net 30 unless agreed). The same vendor and invoice number cannot be received twice.
   2. Approval of invoice: by someone other than the person who received it; above the General Manager's authority only by the Principal.
   3. Entry of invoice: coded to the books, lines equal to the invoice, posted: each line's account debited, Vendor payables credited.
   4. Request for payment: entered invoices due within 7 days of the pay date gathered into a request, one payment per vendor.
   5. Approval of payment: by someone other than the requester.
   6. Payment issued: the books move each payment from Vendor payables to Vendor payments in transit; a remittance advice listing each invoice goes to the vendor.
   7. Invoice marked paid: when the money leaves the funding account; in transit debited, the funding bank credited, one posting per request as it appears on the statement.
   The database holds the separations (approver is not the receiver; payment approver is not the requester), and each stage needs the one before it.
2. **Holds and voids**: an invoice that will not be paid on time is held with a reason and a new date, and the vendor gets both at once (D07 §06). An invoice not yet requested can be voided; an entered one is reversed.
3. **Two rails, chosen per property** (`payables.origination`):
   - Direct ACH: a Nacha CCD file (service class 220, codes 22 and 32, one addenda per payment carrying the invoice numbers) for the bank that originates for the entity. The file carries account numbers, so it is never stored: its SHA-256 is, and the file is rebuilt from the vault on demand and checked against it.
   - A payables network (AvidPay-style): the payments go to the network, which draws the total and pays each vendor by ACH where the vendor is enrolled, otherwise by check. The network holds vendor banking, so no bank details are needed here.
   Both are simulated (`connected = false`) until an agreement and a D16 §03 evaluation exist.
4. **Vendor bank accounts** are sealed in the vault like card numbers (`vault.bank_account`, UPP_VAULT_KEYS, upp_vault only, every opening logged). A new or changed account is told to the vendor at the email on the register, verified by a second person who calls the number already on the register (never one given with the change), and usable 72 hours after the call. A return for a closed, missing, invalid or frozen account (R02, R03, R04, R16) retires it.
5. **Returns** reopen the payment's invoices at stage 3, put the amount back in Vendor payables and tell the vendor.
6. **Purchase orders**: an invoice that matched three ways, or whose difference a manager accepted, is received at stage 1 with the match as its evidence (`bill_from_po_invoice`), approved like any other invoice, and entered by purchase orders' own posting (Received not invoiced debited, Vendor payables credited). `supply.orders.record_invoice` (on a match) and `accept_variance` call it in the same unit of work; `payables.bill.po_invoice_id` references `supply.vendor_invoice` and is unique, so an invoice is billed once. The person who records the invoice is its receiver (the order's requester when none is given). A zero invoice has nothing to pay and is not billed.
7. **Measures** (D07 §12): acknowledged within 48 hours, paid within terms, paid within net 30, counted from the day the payment is issued.
8. **Access**: Accounts Payable (`acct.payables`, stages 1 to 3), Payment Requests (`acct.vendor_payments`, stages 4 to 7; delete cancels a request before it is issued) and Vendor Terms And Bank Accounts (`acct.vendor_banking`). The property manager receives and approves invoices; the bookkeeper requests payments; the accountant and controller approve and issue them.
9. **Screens**: /team/payables (the seven stages with counts, the invoices, the D07 measures, Receive Invoice), each invoice (where it stands in words to read to a vendor who calls, the stage tracker, approve, enter, hold, void, everything said to the vendor), /team/payables/requests (what is ready and what stops each vendor, requests), each request (approve, issue, download the file, mark paid, record a return), /team/payables/settings, and each vendor's terms and bank account.

## Rulings held for the owner's veto

- An invoice falls due counted from its date.
- A payment request takes entered invoices falling due within 7 days of its pay date.
- A new or changed vendor bank account is usable 72 hours after it is verified by a call.
- A vendor is paid only with a W-9 on file (the register already says "Needed before the first payment").
- A vendor with no email on the register is still paid; the notice is recorded as not sent so the office calls.
- Approving and entering an invoice may be the same person; receiving and approving may not, nor requesting and approving a payment.
- Issuing a payment may be done by the person who approved it.

## Not yet built

- Vendor 1099s (F05.15) and the vendor door's payment status (vendor.payments, planned).
- Conflict of interest disclosures (D07 §13) as data that would bar a conflicted person from a vendor's approvals.
- Positive pay and bank feeds that mark a request paid from the statement.
- The real bank and network links: each needs its agreement and D16 §03 evaluation.
