# 0053. Stored payment methods and autopay

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-09 the owner wrote: "we need to be able to securely store credit card, debit card and bank account info for auto payments." Main already sealed card numbers in the card vault (decision 0034) and vendor bank accounts in the same vault (decision 0050). A household could not keep a bank account on file, a bank transfer in the portal was a demonstration entry with no account behind it, and there was no autopay.

Trace: the owner's direction of 2026-12-09, and the cohort gap in the specification `AutopayAndPaymentMethodsSpec_2026-12-09_v01.md` (project files, architecture/payments). That spec compares RentCafe, Rentvine and RentPayment (each one's public help pages, read 2026-12-09) against Nacha's rules and Regulation E. Rent Manager is not a benchmark (owner, 2026-12-06).

## Decision

1. **Household bank accounts** (migration 0048, `payments.bank_method`, `upp.payments.wallet`).
   - The account number is sealed in `vault.bank_account` under the vault key ring. Only the role `upp_vault` can read it, and every opening is logged.
   - The platform shows only the account type, the last four digits and the name on the account.
   - The routing number is checked by its check digit. The account number is typed twice, and the two must match before anything is sealed.
2. **Validation before first use.** Nacha requires every WEB debit's account to be validated "prior to its first use and before any change to the account number" (Supplementing Fraud Detection Standards for WEB Debits, effective 2021-03-19).
   - Validation is by micro-entries: two credits under $1 with the description ACCTVERIFY (Nacha Micro-Entries rule). The household types the amounts back.
   - Only a keyed hash of the amounts is kept. Three wrong answers fail the account.
   - A changed account is a new account, so it is validated again.
3. **ACH debits** (`payments.ach_debit`, `payments.ach_file`, `upp.payments.ach`).
   - A debit from a validated account credits the household at once, against the community's operating account.
   - The day's debits go into one Nacha file: WEB, service class 225, transaction code 27 from checking and 37 from savings, payment type R (autopay) or S (one time), effective the next business day (`upp.payables.nacha.build_debits`).
   - The file's text is never stored, only its SHA-256.
   - A return is recorded by its Nacha reason code. It reopens the balance as a returned-payment charge and emails the household.
   - The status moves only forward (pending, sent, then settled or returned), and the database refuses any other change.
4. **Autopay** (`payments.autopay`, `payments.autopay_run`, `upp.payments.autopay`).
   - **Set-up.** The household sets it up in the portal in three steps: choose, read, sign. It chooses a validated bank account or a saved card, the full balance or a fixed amount, the most that may be drawn in a month, and a day from the 1st to the 28th.
   - **The words.** The authorization is kept word for word, with its SHA-256, the signed name, the time, the address and the browser. The words signed must be the words shown (checked by SHA-256), and the signed name must be the household's. A copy is emailed as a legal notice, which an opt-out does not stop (12 CFR 1005.10(b)).
   - **Never edited.** An authorization is never changed. A change is a new authorization, and the old one is ended in the same step.
   - **The limit.** The limit is the range Regulation E lets a payee agree, so a varying draw inside it needs no separate notice (1005.10(d)(2)). The platform still emails a reminder with the amount and the date three days before each draw, and a receipt after it.
   - **Ending.** The household can end autopay at any time in the portal, or the office can record that the household asked, with how it asked. The end takes effect before the next draw. Removing the card or account it draws on ends it too.
   - **The monthly run.** `run()` draws each home at most once a month, because the table is unique by autopay and month. A failed draw is not retried; the household is told and can pay in the portal.
5. **Fair housing and canon.** Autopay is optional for every household. It is not a condition of the lease, and it carries no fee and no discount. The reminders and receipts are account notices only (D16 notification rule). Resident screens use the household's words and show no tokens or codes (D16 §03 Rule 1).
6. **Screens.**
   - Resident portal: **Payment Methods** (`/pay/methods`), **Autopay** (`/pay/autopay`), and **Sign Your Autopay**. Pay now offers the household's validated bank accounts and shows whether autopay is on.
   - Team console: Accounting, **Autopay** (`/team/autopay`, feature `pay.autopay`). It shows the enrolled homes, the month's draws with failures first, and the bank debits with returns first. From it the office records a return, ends an autopay at the household's request, and (in a demonstration) runs the day.
7. **Simulated rails.** The bank stays simulated until a bank originates for the community under its own D16 §03 evaluation and the Principal's authorization. The card processor stays simulated as in decision 0033. Until then the portal shows the micro-entry amounts as a demonstration.

## Rulings held for the owner's veto

- When the balance is above the household's limit, the limit is drawn and the household is told what is still open, rather than drawing nothing.
- One autopay per home.
- Pay day 1 to 28.
- A failed draw is tried once a month and not retried.
- The household is credited when the debit is made, not when it settles.
- No returned-payment fee.
- After R02, R03, R04, R16 or R20 the account is taken off file. After R05, R07, R10, R11 or R29, any autopay on the account ends and the account is taken off file.
- Validation is by micro-entries only. Instant verification through a data aggregator (RentCafe uses Finicity) needs its own D16 §03 evaluation.
- Business days count weekends but not yet Federal Reserve holidays. The bank's calendar governs once it is connected.
- The office cannot enroll a household by phone. Authorization is the household's own act in the portal. A phone authorization (Nacha TEL) would need a recorded script.

## Not in this decision

The live bank link and the live card link, an autopay for a part of the balance by percentage (Rentvine offers one), and card account updater service.
