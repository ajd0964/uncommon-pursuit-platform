# 0044. The Daily Resident Digest

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The canon delivers the Daily Resident Digest through Elevated Living (D04 v92 §05A; D03 v94 move-in touchpoints). Absorbing Elevated Living (owner, 2026-12-08) means the platform carries it. Second PR of the absorption queue in `architecture/ElevatedLivingHappiNestCoverage_2026-12-08_v01.md`.

Trace: D04 v92 §05A (purpose, channel by the resident's preference, every evening and never skipped, the seven content categories, households by salutation only, voice, frequency and category opt-outs, authorship by the General Manager and never template-assembled); D16 v80 (scheduled events among the few app messages); register F01.07 (Register-governed communications).

## Decision

1. **Schema `digest`** (migration 0040): `edition` (one per property per day), `item` (entries in the seven D04 categories), `preference` (each resident's frequency, left-out categories and channel), `delivery` (who each edition went to, how, with the message record). Once an edition is published nothing in it changes, and a published edition is never deleted.
2. **Writing.** The Daily Digest screen (rail: Operate) opens tomorrow's edition. The team writes each entry. Beside the editor, What the Record Shows lists tomorrow's move-ins and move-outs by household salutation (never a home site), open maintenance and the other categories, as prompts; the platform never writes an entry.
3. **Sending.** Publish and Send sends at once to every adult on a current lease, by each person's choice of email, text or both, leaving out the categories they declined, through the platform's messaging for the community purpose so their opt-outs also hold. The figures show whether tomorrow's Digest is done, evenings missed in the last 30 days (counted from the first Digest), the residents the last edition reached, and how many chose daily, weekly or none.
4. **Residents.** Account, Daily Digest: how often (every evening, Sunday evenings only, not at all), how (email, text, both) and which kinds of news, plus the recent editions to read.

## Rulings held for the owner's veto

- Weekly means the Sunday evening edition (for Monday).
- The default for a resident who has not chosen is every evening, by email, every category.
- Publishing sends at once. Sending at a set evening hour waits for the platform's job runner (deployment, enabler E06); until then the writer publishes in the evening.
- Any team member with the property in scope may write and send; the record names who. D04's named coverage writer and District Manager fallback will be enforced through the role editor being built in "Build role-based dashboards".
- A text carries the Digest up to 1,600 characters. Push notifications come with a native app.

## Not in this PR

Scheduled and tag-targeted broadcasts (coverage map row E07) wait for the same job runner and for tags; they will follow the Digest's pattern.
