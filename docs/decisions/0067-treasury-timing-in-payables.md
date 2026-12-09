# 0067. Treasury timing in payables: pay on the last fee-free day, by the method that earns

Date: 2026-12-09
Status: Accepted (rulings held for the owner's veto)

## Context

The owner (2026-12-09): "i will maximize the use of credit cards, lines of credit and interest bearing accounts for the miximizing of rewards, interest earned and minimizing/removing interest charges and not late fees, finance charges". Accounts payable (decision 0050) paid every entered invoice due within seven days of the pay date, so cash left up to a week early and an early-pay discount was never weighed. The memo "Paying Vendors for Rewards, Interest and No Fees: Treasury Timing and Ramp" (2026-12-09) recommended building the timing ourselves; the owner's rule (2026-12-09) is to build internally where we can do so at the best quality and delivery, and this is plain arithmetic on data we already hold.

D07 v68 §12 measures payment 100% within agreed terms and 90% within net 30 (cited in decision 0050). Paying on the due date meets both; paying earlier only gives up interest.

## Decision

1. **A plan for every open invoice** (`upp.payables.treasury.plan`): the date it is paid, the method, and the reason in words, shown on the invoice, the payment request and the Payment Calendar.
2. **The last fee-free bank day.** An invoice is paid on its due date, or the last bank day before it when the due date is a weekend or a Federal Reserve holiday (federalreserve.gov/aboutthefed/k8.htm, read 2026-12-08: a Sunday holiday closes the Monday after; on a Saturday holiday the Reserve Banks open the Friday before). Past due is paid now and says so.
3. **Early-pay discounts.** A vendor's terms can carry a discount (for example 2/10 net 30). It is taken when its annualized value, d / (1 − d) × 365 / (net days − discount days), is above what the property's cash earns; 2/10 net 30 is about 37.2% a year. Then the invoice is paid on the discount date. The payment carries the net amount; at issue the books debit Vendor payables for the invoice, credit in transit for the net and credit Purchase discounts for the difference. A returned payment reverses the discount too, so the invoice is owed whole again.
4. **Requests follow the plan.** A payment request for a date gathers the entered invoices whose plan date is on or before it; the seven-day window is gone. The request page opens on the next date with something to pay.
5. **Method.** A card is recommended only where a card program is connected, the vendor takes a card, and its surcharge is zero: we pay no card surcharge. Otherwise ACH. No card program is connected (`payables.origination.card_program` is empty), so every payment goes by ACH. The owner chose ACH only for now (2026-12-09); a card program would need the Principal's authorization after its D16 §03 evaluation.
6. **Cash needed by date.** The Payment Calendar shows, for the next 45 days, each date's invoices, discounts and cash needed, so the operating account holds what each day needs and the rest can stay in the interest-bearing account.
7. **Measured.** Accounts Payable shows early-pay discounts taken and late fees and finance charges paid; the target for the second is none. A late fee or finance charge a vendor bills is coded to its own account, Late fees and finance charges, so it cannot hide in repairs.

## Rulings held for the owner's veto

- Purchase discounts are other income, below NOI, so a discount does not lift operating results; Late fees and finance charges are other expense.
- A discount is weighed against the cash yield set on Payment Settings, not against the rate on a line of credit; a line is drawn only to avoid a late fee or capture a discount (memo), which the platform does not yet automate.
- The calendar looks 45 days ahead.

## Not yet built

- Card execution. The owner chose ACH only for now (2026-12-09, "Not now, ACH only" on Ramp's card); a card program needs a new decision and its D16 §03 evaluation.
- Sweeping surplus cash and drawing a line of credit; both need the bank connection.
- The per-property operating cash minimum, which is the owner's figure to set.
