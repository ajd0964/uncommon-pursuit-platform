# 0034. Card vault, merchant onboarding and risk rules (own card processing, stage 2)

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner directed on 2026-12-08 that the platform be its own card processor. The design memo of the same day ("Running Our Own Card Processing") puts the card vault, the onboarding of each community as a sponsored merchant, and risk monitoring in stage 2, because none of them needs the sponsor bank. Stage 1 (decision 0033) built card payments and settlement on a simulated processor.

Trace: the owner's direction of 2026-12-08 and the design memo. The memo's public sources say a payment facilitator is responsible to its acquirer for onboarding and monitoring its sponsored merchants (Visa), and that a sponsored merchant above $1,000,000 a year in Visa or Mastercard volume signs directly with the acquirer (Venable LLP). Both were read 2026-12-08. No cohort comparison was run for this decision.

## Decision

1. **The vault** (migration 0031, schema `vault`, `upp.payments.vault`).
   - A card number is checked first: digits only, 13 to 19 long, the Luhn check digit, a brand we take, and not expired. The security code is checked for shape and then dropped. It is never stored, sealed or otherwise.
   - The number is sealed with AES-256-GCM under the vault's own key ring (`UPP_VAULT_KEYS`), separate from the platform's data keys. The seal is bound to the card's token, so a sealed number copied to another row will not open.
   - Only the database role `upp_vault` can read or write the vault. The application and ledger roles get "permission denied", and the tests prove it. Each sealing, opening and removal is written to `vault.access_event`, which is append-only.
   - The rest of the platform sees a card only through `vault.card_facts` and `vault.cards_for`: the token, brand, credit or debit, last four and expiry. A signed-in person sees only their own cards.
   - A keyed fingerprint (HMAC-SHA256 under `UPP_VAULT_FINGERPRINT_KEY`) lets the risk rules count repeat cards without the number.
   - A sealed card never changes. A household can remove a saved card. Its sealed number stays as the record behind payments already made, but it can no longer be opened.
2. **Resident card entry.** The portal's Pay screen takes the card number, expiry and security code when a card is chosen, and offers to save the card. Saved cards appear as Brand ending 1234 and can be removed. The number goes straight to the vault, and only the token goes on to the payment.
3. **Onboarding** (`payments.merchant`, `payments.merchant_owner`, Card Payments, Onboarding).
   - A community takes no card until the facts the sponsor bank will ask for are on file: legal name, the last four digits of the tax id, the settlement account (one of the community's operating accounts), expected annual card volume, largest single payment, and the people who own or control it, with at least one who controls it.
   - The office then turns card payments on. They can be turned off at any time. Ownership shares cannot add up to more than 100%.
   - Expected volume above $1,000,000 a year flags the community to sign its own agreement with the acquirer. The flag shows on both card screens.
4. **Risk rules** (`payments.risk_rule`, `upp.payments.risk`). The rules are kept as data, so the office can change a threshold without a release. They are checked before a card leaves the platform. A payment a rule holds is recorded as declined with the rule's reason and never reaches the processor. Starting rules:
   - more than the community's largest single payment ($5,000 if onboarding sets none);
   - 5 card attempts from one household in 24 hours;
   - 3 declined cards from one household in 24 hours;
   - 3 different cards from one household in 24 hours.

   The chargeback share of card sales over 30 days is watched against 1% and shown on the Risk panel with the refund share and the count of held payments. It is shown, not enforced.
5. **The simulated processor** opens a vaulted card from the vault, as the real link will in stage 3, and declines the published test cards 4000 0000 0000 0002 and 4000 0000 0000 9995.

## Rulings held for the owner's veto

- Only the last four digits of the tax id are kept on the platform. The full number goes to the sponsor bank.
- Owners of 25% or more and one controlling person are asked for, in the manner of US beneficial-ownership practice.
- The starting risk thresholds above, and the 1% chargeback watch line.
- The demo community is onboarded with synthetic details so its residents can pay by card.

## Not in this stage

The live authorization link and network tokens are stage 3. ACH origination is stage 4. In production the vault would run as its own service on its own network segment, under PCI DSS Level 1 service-provider controls and with keys in a managed key store. This stage builds the boundary in the database (its own role, schema and key ring) so that the move later is a deployment change, not a redesign.
