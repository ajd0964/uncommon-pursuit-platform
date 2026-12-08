# 0043. Polls

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08, minutes after the surveys merged (decision 0039, PR 45), the owner wrote "polls needs to be added". The coordinator's brief: quick one-question polls to a property or a chosen group, through the portal, text, email and broadcasts, with live results, offered to the team as well.

Trace:

- The owner's direction of 2026-12-08, above.
- Register v04 F11.11, Post-interaction surveys: polls reuse its engine (invitations, opt-outs, portal and link pages) for a question that is not about an interaction.
- D04 v92 §07: the Quarterly Resident Survey shapes the programming calendar. A poll answers the programming question in between (which Saturday, which amenity next) without waiting for the quarter.
- D16 v80 §07, as recorded in decision 0039: every message must earn its place. A poll is one question, never counts toward the survey gap, and can be answered by a one-number text reply.
- D24 v15, as recorded in decision 0039: answers stay on the platform.

Not yet traced: no cohort citation names polls specifically. The resident-app teardown (Elevated Living, HappiNest) is the place to confirm whether either offers them.

## Decision

1. **A poll is a survey of kind `poll`** (migration 0038), with exactly one question: choose one of two to eight choices, or yes or no. It is never part of the standard set and never triggered by an event, and any number can be open at a property at once (the one-live-per-kind index now excludes polls).
2. **Drafted, then sent once.** The team writes the question and saves a draft; nothing is sent. Sending publishes the poll and records who it asked (`audience_key`, `audience_label`) and when it closes (`closes_on`, at most 60 days ahead). After that the question never changes, and a trigger refuses any change to who it asked or any later closing date. **Close Now** retires it early.
3. **Who it asks**: every household, the households with an open balance, one street, or listed home sites (the broadcast audiences, decision 0032), one invitation per person; or the community's team (parties holding `team_member` at the property).
4. **How households hear of it.** The team picks text, email or portal only. A text or email poll is recorded as a **broadcast** (`comms.broadcast`, purpose `survey`, linked from the poll by `broadcast_id`), so it sits in the broadcast record beside the others, while each person gets **their own link** in their own message. Opt-outs from surveys apply per channel. Anyone the channel cannot reach finds the poll in their portal. The team is asked in the console, on Today and on the Polls screen.
5. **Answering**: by the link with no sign-in, in the resident portal, in the team console (one tap), or **by a text reply of one number**. The Twilio hook passes each inbound text to `survey.answer_by_text`. A reply of one number from someone whose newest open poll reached them by text records that choice (`via = 'text'`) and sends back "Thank you. Your answer, …, is counted." Any other text stays the ordinary message it already was. A second number never changes an answer.
6. **No follow-ups, no scores.** `survey.record` opens no follow-up for a poll and refuses an answer after the poll closes. Polls are kept out of the Surveys screen's figures (invited, response rate, NPS, ratings, confirmed satisfaction), its response list and its survey set.
7. **Live results.** The poll screen shows each choice's count and share, the response rate, how each person was reached and how they answered, and every answer with the person's name and home site. It refreshes every 30 seconds while the poll is open. `survey.poll_tally` is not granted to anyone. The team reaches it through `poll_tally_mine` for its own properties, and a respondent reaches it through `poll_tally_mine` or `poll_tally_link`, only after answering and only when the team shows results.
8. **On the record.** Each answer appears on the household timeline as "Poll answered", with the choice and "by text reply" where it applies. The rail gains **Polls** under Insight, with the count of open polls. The Broadcasts screen points to polls for any question that needs counted answers.

9. **Rights** (decision 0040). Polls is its own feature, `insight.polls` (F11.11, View, Add, Edit, Delete; Delete means closing a poll early or discarding a draft). `/team/polls` is guarded by it, and Close Now and Discard post to `/retire` and `/withdraw` so they need Delete. The rail entry shows only to those with View. Answering a poll the team was asked is open to every team member, on Today as well as on the Polls screen.

## Rulings held for the owner's veto

- A poll is open at most **60 days**; the form suggests **7**.
- Respondents see results only once **5** answers are in, and only if the team leaves "show results" on. It is on by default.
- Answers are **named** to the team, as surveys are (decision 0039).
- A poll **does not count** toward the 14-day survey gap.
- A text reply of one number answers the person's **newest** open text poll. With two open, the next number answers the older one.
- Team polls are answered **in the console only**, with no text or email.
- Property Manager holds all four rights on Polls; Community Ambassador may view and send (Add); other team roles view through their Insight grant.
- Who a poll asks is fixed at its first save. Switching between residents and the team starts a fresh draft.

## Not in this change

- Survey and poll trends over time, verbatims grouped by Signature for the Quarterly Review, and the Reviews tab tie-in (the rest of surveys stage 2).
- Poll widgets on the role dashboards (after PR 42 merges).
- Polls to guests (there are no stays on the platform yet) and to owners and investors (their doors are frames).
