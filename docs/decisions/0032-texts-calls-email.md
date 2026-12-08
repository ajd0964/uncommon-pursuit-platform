# 0032. Texts, calls and email with residents, one at a time or many at once

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner wrote that the "system needs to include all communication methods... sms, voice, email", that "it should include broadcast communication capabilities as well", and that "residents need to have the ability to opt out". On the same day the owner chose Twilio for texts and calls and SendGrid for email (decision card).

Trace: the owner's direction of 2026-12-08, and the household timeline (decision 0030), which kept a Communications kind waiting for this work. No cohort comparison was run for this decision.

## Decision

1. **One record of every message** (migration 0029, `comms.message`). Each text, call and email with a household is recorded once, in either direction. The record keeps the person, the lease, the channel, the purpose, the number or address used, the words, and what happened:
   - logged: no provider keys are set, so nothing left the platform;
   - sent, delivered or failed, as the provider reports;
   - suppressed: the person opted out, or there is no number or address for that channel. The reason is kept;
   - received: an incoming text, or a call noted by the team.

   What was said, and to whom, never changes. Only the delivery status moves, and only forward.
2. **Purposes.**
   - **Account and service:** the household's account, requests, inspections and one-to-one messages from the office.
   - **Community news:** broadcasts.
   - **Required notice:** notices the lease or the law requires. Opt-outs do not stop these.
3. **Opt-outs** are rows in the consent ledger (`identity.consent`, granted = false) by person, purpose and channel. A message is allowed unless the person's latest row says no.
   - The team sets them from the household's People card, recorded as "asked the office".
   - The resident sets them in the portal under Account, How We Reach You.
   - Nothing is deleted. Each change stands over the one before it.
4. **STOP by text.** A reply of STOP (or STOPALL, UNSUBSCRIBE, CANCEL, END, QUIT) stops every text to that person, required notices included, because the carriers block them. START, UNSTOP or YES restores texts. A required notice to someone who replied STOP goes by call, email or the method the lease requires.
5. **From the household record.** The Messages card sends a text, an email or a call that reads the message aloud, notes a call made or taken on the team member's own phone, and shows the last five messages with their status. The timeline's Communications kind shows every message.
6. **Broadcasts** (`/team/broadcasts`, `comms.broadcast`).
   - **Audience:** every household, households with an open balance, one street, or listed home sites.
   - **Before sending:** the page shows how many people will get it, how many opted out and how many have no number or address.
   - **Copies:** each person gets their own copy on their own record. The broadcast page lists each copy and its status.
7. **Providers** (`upp.comms.providers`). Texts and calls go through Twilio's REST API and email through SendGrid's v3 mail send, using the standard library only.
   - **Keys:** set in server settings (`UPP_TWILIO_ACCOUNT_SID`, `UPP_TWILIO_AUTH_TOKEN`, `UPP_TWILIO_FROM`, `UPP_SENDGRID_API_KEY`, `UPP_SENDGRID_FROM`, `UPP_PUBLIC_URL`). Until they are set, every message is logged and the screens say so.
   - **Incoming:** replies (`/hooks/twilio/sms`) and delivery receipts (`/hooks/twilio/status`) are accepted only with a valid Twilio signature (HMAC-SHA1 over the URL and fields, per twilio.com/docs/usage/security, read 2026-12-08). The test suite checks the signature code against Twilio's own worked example.

## Rulings held for the owner's veto

- Required notices ignore opt-outs, except by text after STOP.
- One-to-one messages from the household record are always Account and service or Required notice. Community news goes by broadcast.
- An incoming text from a number the platform does not know is not kept.
- A call sent from the platform reads the message aloud once. Recording calls and two-way calling through the platform are not part of this change.
- Email is plain text.
