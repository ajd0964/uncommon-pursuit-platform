# 0031. How households pay: electronic preferred, no cash or personal checks

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner set the payment policy in three messages: "we accept all payment methods but prefer electronic or ccard, debit", then "no cash", then "no personal checks". Before this, office payment entry offered only check, money order and cash. The resident portal recorded every demonstration payment as a bank transfer. The books had no debit card or cashier's check method.

Trace: the owner's direction of 2026-12-08, which is the governing authority for which payment methods a property takes. No cohort comparison was run for this decision.

## Decision

1. **The policy** lives in one place (`upp.receivables.methods`).
   - **Preferred:** bank transfer (ACH), credit card and debit card.
   - **Also accepted:** money order and cashier's check.
   - **Not accepted:** cash and personal checks.
2. **The order on screen.** Wherever a payment is taken or promised, the preferred methods come first, under a "Preferred" group. The other accepted methods follow under "Also accepted". A line under each form says that cash and personal checks are not taken.
3. **Office payment entry** offers only the accepted methods and refuses any other. The reference field asks for a money order or cashier's check number, or the card's last four digits. A full card number is still refused by the books (D16 §08).
4. **The resident portal's Pay screen** lets the resident choose bank transfer, credit card or debit card. It says that money orders and cashier's checks are welcome at the office.
5. **Promise to Pay** asks how the household plans to pay. The answer is optional and is recorded once with the promise, and the household record shows it ("paying by credit card").
6. **The books** (migration 0028) add debit card and cashier's check. A trigger refuses any new payment recorded as cash or a personal check. Payments recorded either way before the policy stay as they were, and statements name them in plain words.
7. **Plain words.** Statements, the journal entry page and the household timeline name each method in words ("Bank transfer (ACH)", "Debit card") instead of the stored code.

## Rulings held for the owner's veto

- A cashier's check counts as certified funds and is accepted, alongside money orders. The owner barred personal checks, not checks of every kind.
- Card fees and surcharges are out of scope. Nothing is added to a card payment.
- Online payment in the portal is limited to the three preferred methods. Money orders and cashier's checks are taken at the office.
