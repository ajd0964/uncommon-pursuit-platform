# 0033. Card payments and settlement in our own books (own card processing, stage 1)

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner wrote: "we will be our own credit card processor." The design memo of the same day ("Running Our Own Card Processing", a Claude Doc in the project) recommends that the platform own every part of card payments that the networks allow a non-bank to own, with a sponsor acquiring bank as the only outside party in the money path, and that the acquirer settle straight to each community's own bank account so the platform never holds the money. The memo splits the build into four stages. Stages 1 and 2 need no bank.

This decision is stage 1: card payments and their settlement, kept in our own ledger.

Trace: the owner's direction of 2026-12-08 and the design memo. The memo's sources are public (Visa and Mastercard payment facilitator pages, Nacha Third-Party Sender rules, Venable LLP articles), all read 2026-12-08. No cohort comparison was run for this decision.

## Decision

1. **A card payment is a payment intent** (migration 0030, `payments.intent`). It moves only forward, along the card networks' path:
   - created, then authorized or declined;
   - authorized, then captured or voided;
   - captured, then settled, refunded or charged back;
   - settled, then refunded or charged back.

   Every step is written once to `payments.intent_event`. A database trigger refuses any other change. A card number is never stored, only the processor's token and the last four digits for the receipt; a token that looks like a card number is refused.
2. **The household is credited at capture.** Capture records the payment in `ledger.payment` through the same code as every other payment (`receivables.record_payment_in`), so it is applied to the oldest charges first. The money is posted to the community's **card clearing** account, never its operating bank, because the money has not arrived yet. Card clearing is opened on first use, as a `ledger.bank_account` with the new purpose `card_clearing`.
3. **Settlement** (`payments.settlement`, `payments.settlement_line`). The acquirer's settlement file is one deposit: one batch reference and date, one row per sale, refund or chargeback, with its fee. Importing it:
   - matches each line to a card payment by the processor's reference and amount;
   - keeps any line that does not match as an **exception**, with the reason, listed first for the office;
   - marks matched sales settled;
   - posts the deposit as one journal entry: card clearing credited with the gross, the operating bank debited with the net, and **card processing fees** (an operating expense account, opened on first use) debited with the fees.

   A file is refused whole if it cannot be read, holds more than one deposit, was imported before, or nets to nothing.
4. **Refunds and chargebacks** reopen the household's balance by the same amount, as a `returned_payment` charge: resident receivables debited, card clearing credited. The office refunds from the Card Payments screen.
5. **The processor is simulated** (`upp.payments.processor.SimulatedProcessor`) until the sponsor bank is connected in stage 3. The rest of the platform talks only to the `Processor` shape, so the real link replaces it without other changes. Test tokens approve or decline in the manner of every processor's sandbox. The screens say plainly that no money moves.
6. **Screens.**
   - Team console, Accounting, **Card Payments** (`/team/card-payments`): waiting to settle, last deposit, deposits, exceptions; import a deposit by file or pasted rows; the deposits; recent card payments with Refund.
   - **Deposit** (`/team/card-payments/settlements/{id}`): gross, fees, net, exceptions, and every line with its household and result, linked to the journal entry.
   - Resident portal, Pay: credit and debit cards now go through the payment intent path. Bank transfer (ACH) is unchanged until stage 4.

## Rulings held for the owner's veto

- The household is credited when the card is captured, not when the money settles. A later refund or chargeback reopens the balance.
- Rent is authorized and captured in one step; there is no separate capture.
- A deposit is posted whole even when a line does not match. The money arrived; the difference stays visible in card clearing until the office resolves it.
- Settlement files are read in the column layout above until the sponsor's processor names its own format in stage 3.
- A settlement posts to the community's own operating account, following the memo's direct-settlement recommendation.

## Not in this stage

The card vault and tokenization service, property onboarding with the $1 million direct-agreement flag, and risk rules are stage 2. The live authorization link is stage 3. ACH origination is stage 4.
