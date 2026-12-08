# 0039. Resident and guest surveys

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for "resident and guest surveys". The coordinator's brief set the scope: a survey builder; surveys after move-in, after a service request, at renewal and after a guest stay; quarterly and annual surveys; delivery by text, email and the portal under the opt-outs; results by property; low scores routed to the team; answers on the household timeline; a tie to Reviews; the role dashboards.

Trace:

- Register v04 F11.11, Post-interaction surveys (Parity; Adjacent STD03, offered by 4 of 4). F11.03, Emotional Signature evidence capture ("no signature is scored by survey alone"). F06.03, the Recovery Sequence.
- The canon, read from the renderings at the Artifacts root on 2026-12-08:
  - D02 v157 §02, The Seven Standards.
  - D02 v157 §21: "These are not survey items." The Quarterly Review reads Resident Voice "verbatim ... not summarized".
  - D02 v157 §25: maintenance satisfaction surveys reviewed monthly, with the General Manager following up on "any interaction that fell below the standard"; the Q1 calendar names the "NPS survey".
  - D02 v157 §06, Recovery Sequence step 5: "Is this resolved to your satisfaction?"
  - D03 v94 §14: when to ask for a review, and never during an unresolved issue.
  - D04 v92 §07 (the Quarterly Resident Survey shapes the programming calendar), §10 (renewal preparation at 120 days) and §15 (review solicitation is never automated).
  - D12 v87 §03 (Net Promoter Score, quarterly), §04 (Day 5 post-move-in satisfaction) and §05 (95% confirmed maintenance satisfaction).
  - D13 v85 §03 (follow through within 24 hours).
  - D16 v80 §07 (satisfaction follow-up within 48 hours; every message must earn its place).
  - D24 v15 (information is never shared with third parties without consent; survey answers stay on the platform).
- Guest questions draw on the Guest Experience draft held for counsel (PROPOSED D25 v05 §13, §15), used as design input as the owner directed on 2026-12-04.

## Decision

1. **Surveys belong to a property** (migration 0035, schema `survey`, `upp.survey`). A survey is built from questions of five kinds:
   - likely to recommend, 0 to 10, asked at most once per survey;
   - a rating, 1 to 5;
   - a yes or no that confirms satisfaction;
   - choose one, from two to eight choices;
   - the person's own words.

   Each question may name the Standard it asks about and the Emotional Signature its answers are evidence for.
2. **No signature is scored** (D02 §21). Answers are evidence. The response screen shows the Standard and the Signature beside each answer, in the person's own words.
3. **Draft, then live, then retired.** A draft is edited freely. Once published, a survey's words and questions never change, in the database as well as on screen, so every answer reads against the question as it was asked. A revision is a new draft. Publishing it retires the survey it revises. One survey of each triggered kind is live at a property at a time.
4. **The standard set** (`upp.survey.standard`) puts six surveys live with one action:
   - Your First Days Home;
   - Your Service Request, whose first question is the Recovery Sequence's own "Is it resolved to your satisfaction?";
   - Before We Talk About Your Renewal;
   - the Quarterly Resident Survey;
   - the Annual Resident Survey, which asks "What, if anything, makes this place different?" (D04 §15) and "Who on our team has made a difference for you?";
   - Your Stay, for guests.
5. **When surveys go** (`run_due`, the Send Surveys Owed Today button, and `python -m upp.survey.run` for the server's scheduler):
   - after move-in, from day 5 through day 30;
   - within 48 hours of a service request being resolved, to the person who reported it;
   - 120 to 90 days before a lease ends, so anything outstanding is put right before the Renewal Conversation;
   - each quarter from the quarter's second month, with the first quarter's survey being the annual one.

   An invitation is recorded once per person, reason and subject, so a run can repeat safely.
6. **Delivery** goes through the comms layer (decision 0032) under a new purpose, Surveys:
   - by email where the person has an address and allows surveys by email, else by text;
   - every send is recorded on the household's record, including the ones not sent and why;
   - every invitation also waits in the resident's portal, so a person who has opted out of both channels can still answer;
   - residents opt out of surveys by channel under How We Reach You, and the team can do the same from the People card.
7. **The link** (`/s/{token}`) needs no sign-in. Its token is 24 random bytes, and only the token's SHA-256 is kept. The page sends no referrer and asks not to be indexed. The database answers it through two narrow functions, `survey.open_link` and `survey.submit_link`. A response and its answers are recorded once and never change.
8. **Follow-ups open in the same transaction as the response:**
   - **Below the standard** (0 to 6 of 10, 1 or 2 of 5, or a No): a follow-up for the General Manager, due within 24 hours. It shows on Today under Needs You Now, on the rail's count and on the Surveys screen. It closes once, with what happened: resolved and confirmed, reached and still being resolved, or not reached. A recovery cannot close without a note.
   - **Delighted** (9 or 10, or every answer at the top): a note to invite a review, in person or by phone, for the team member who took care of them. It is never opened while the household has an open service request or an open recovery (D03 §14). The platform never sends the invitation itself, and the thank-you page carries no review link (D04 §15).
9. **The Surveys screen** (Insight, Surveys; also a tab on the community record) shows the figures for the last 90 days:
   - Net Promoter Score;
   - resolved to their satisfaction, against the 95% standard;
   - share of ratings at 4 or 5;
   - response rate;
   - follow-ups owed and those past 24 hours;
   - households ready to invite a review.

   Below the figures are the follow-ups, the latest responses in the person's own words, the survey set and when each survey goes.
10. **The household timeline** gains a Surveys kind: each answer, with likely to recommend and the person's words, and each follow-up opened and closed.

## Rulings held for the owner's veto

- Cadences: a move-in survey from day 5 to day 30; a service survey within 48 hours; a renewal survey from 120 to 90 days before the lease ends; the quarterly survey from the quarter's second month; the annual survey in the first quarter; a guest survey 48 hours after departure.
- No one gets more than one survey in 14 days, except a service follow-up, which waits 7. Anyone who has lived here under 30 days is left out of the quarterly survey.
- Links stay open 14 days (7 for service).
- Thresholds: below the standard is 0 to 6 of 10, 1 or 2 of 5, or a No. Delighted is 9 or 10, or every answer at the top of the scale.
- A recovery follow-up is owed within 24 hours. An invitation to review is noted for 7 days.
- Figures are shown from 10 answers for Net Promoter Score and from 5 for the percentages.
- Answers go to the team with the person's name, and the survey says so. Nothing is anonymous, so that every answer can be followed up.
- Email first, then text.
- One survey is sent to each person on a lease, not one per household.

## The gap

Guest surveys wait on guest stays. The platform holds no reservations or departures yet, so Your Stay is live but nothing sends it. It will go 48 hours after departure, apart from the note of thanks (PROPOSED D25 §13), once stays are on the platform.

## Not in this change

The following come in the next change: trends over time by property and by survey, verbatims grouped by Signature for the Quarterly Review, the tie on the Reviews tab, and the surveys widgets on the role dashboards.
