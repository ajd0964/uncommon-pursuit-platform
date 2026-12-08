# 0036. Reviews on every property (review pass PR I)

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked for a Reviews section on every property screen, covering online ratings and residents' reviews.

Trace: the owner's direction of 2026-12-08. No cohort comparison was run for this decision, and no outside source was read for it.

## Decision

1. **One record of reviews per property** (migration 0033, schema `reputation`, `upp.reputation.service`). Each review keeps its stars, words, date and source: a resident in the portal, or Google, Facebook, Yelp, the Better Business Bureau or another site, brought in by the team as posted, with the name as shown and a link. A review's words and stars never change and a review is never deleted. The property's reply is added beside it, once.
2. **Site ratings over time** (`reputation.platform_rating`). The team records each site's headline rating and review count with the day it was read. Readings are append-only, so the change since the last reading is shown.
3. **The Reviews tab** on the property record (`/team/community/reviews`) shows the online rating across sites (weighted by each site's review count), the resident rating over 12 months, reviews awaiting a reply (those at 3 stars or fewer flagged in plum), and the spread of stars. The review list filters to all, awaiting reply, or 3 stars or fewer, and each review takes a reply in place. The side rail holds the site ratings and the form to bring in an online review.
4. **Residents** write a review from their portal (Account, Review your community). They see their own latest review and the community's reply, never another household's. Row-level security lets a resident write only as themselves, for the community they live in, dated today.

## Rulings held for the owner's veto

- Residents' reviews are seen by the team only. Nothing is published to a website.
- One resident review per person every 30 days.
- The resident rating is shown from 5 reviews in the last 12 months.
- A site rating counts for 90 days; older readings are shown, marked Stale, and left out.
- A reply to an online review is recorded here, and the team posts the same words on the site.

## Outside dependency

Pulling online reviews and posting replies automatically needs each site's business access (for example, Google's for the business profile). Until then the team brings reviews in by hand. Choosing to connect them is the owner's decision; nothing here depends on it.
