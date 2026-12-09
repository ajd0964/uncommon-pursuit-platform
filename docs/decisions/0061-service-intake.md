# 0061. Service intake from any channel, with AI proposing how to file it

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

This is AI-3 of the AI Strategy (register A28, Service intake from any channel). D16 §03 Rule 2 is Accept Every Channel: a need reaches the team by text, email, a call, a voicemail, a letter or a word at the office, and each is recorded the same way. Before this, a team member filed a request from the household screen with the words retyped, and the clock started when they pressed the button. A text that sat unread overnight lost its night on the clock. Ara's standing direction of 2026-12-08 (pictures, voice and transcripts so there is no miscommunication) also asks that the person's own words travel with the request. Trace: F01.08, F06.01; D02 §06 Service Standards.

## Decision

1. **Intake** (`service.intake`, migration 0056).
   - A need is kept in the person's own words, with how and when it reached us, the household where known, and the message on the record it came from.
   - It waits until a named team member files it as a request or closes it with the reason (`service.intake_outcome`: not a service need, or already filed).
   - Both tables are append-only. The decision row records who decided and when; a decision without a named person is refused by the database.
2. **The clock runs from arrival.** The request filed from an intake takes the intake's arrival time as its reported time, so the D02 §06 response and resolution clocks run from when the person asked. The request keeps the words exactly as received.
3. **Every channel on the record feeds it.** A Service Request button on a call (its latest transcript), an email conversation (the last message from the other side) and each incoming message on the household screen opens intake with the words, the channel, the time and the sender filled in. A team member can also write one down by hand, with the time it reached us (last night's voicemail is given last night's time).
4. **AI proposes, a person files** (`upp.ai.intake`, register A28, L1).
   - Where A28 is switched on at the community, the words go through `service.draft` and the model returns the category, a one-line summary and the one question to ask. The proposal is prefilled in the filing form beside the words.
   - Every draft guard holds: names, phone numbers and account numbers are replaced before the call; the fair housing wording guard reads the proposal (surface `service`); the proposal is a ledger row with subject `intake`.
   - Words about safety, health, an accommodation, discrimination, the law or someone's welfare go to a person with no model call. The intake screen names the topic. For safety it preselects an emergency request for the person to confirm. For an accommodation it links to the fair housing request form so the 10-day clock starts.
   - The filing is the proposal's review: approved when filed as proposed, edited when changed, discarded when closed. Intake proposals are decided on the intake screen and are left out of the general AI Drafts queue and its count.
   - With A28 off, intake works the same from the words alone.
5. **Access and rail.** New catalog feature `service.intake` (View, Add, Edit; route `/team/intake`). It is granted to the roles that file requests: the property, district and maintenance supervisor roles through `service.*`, Community Ambassador VAE, Leasing Consultant VA, Asset Manager V. Technicians and housekeepers report from Field Mode as before. The rail shows Intake under Service with the waiting count.

## Rulings held for the owner's veto

- Only words go to the model. Photos stay on the platform: a photo can show a person, and photos of people are a protected-trait proxy in the fair housing audit.
- A safety topic preselects an emergency request. The person confirms or changes it; nothing is filed on the topic alone.
- Intake waits for a person. Nothing becomes a request on AI's word, even with a confident proposal (D16 §03 Question 1, D24 §11).
- Close reasons are two: not a service need, or already filed. Anything else is filed, so no need is lost to a reason.
- The AI Drafts queue shows a close draft read-only with Open In The Close (`upp.close.assist.close_path`), since a close draft is decided beside its task (decision 0060).
- The technician brief and notices (A29) and Recovery Sequence support (A30) follow as AI-3b.
