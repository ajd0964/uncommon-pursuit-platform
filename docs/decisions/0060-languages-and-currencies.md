# 0060. Languages and currencies: the person's own language, reviewed translations, ASC 830 currency

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-09: the system has to be "multilingual, multicurrency". Every door and message must be readable in the person's own language, and money must be held, posted, revalued and reported in more than one currency.

Before this decision every string was English in the templates, `money()` printed dollars, and the books opened in USD only. The forked library (python-accounting, decision 0002) carries a currency on each account, transaction and ledger row and a `multi_currency` flag on its entity, and forces each transaction into its main account's currency (`Transaction.validate`). It has no exchange rates, no revaluation and no translation.

Canon trace, read from the Artifacts root on 2026-12-09:

- D04 v92, Language Access During Residency: a resident whose primary language is not English "is entitled to the full standard"; for notices requiring understanding or action, "The standard is not that a translated version is available if asked for; it is that it arrives with the notice."
- D03 v95, Language and Cultural Accommodation: the Prospect Profile "captures only what the prospect asks for: a language for the tour".
- D16 v80, Rule 5: "Every automated message ... is written in The Register"; system language is customized before activation.
- D15 v80, Vocabulary Standard (resident, not tenant; home, not unit; concern, not complaint). D17 v94 S-02: the team's language fluencies and interpretation resource.
- No canon document governs currency.

Law: HUD Office of General Counsel, LEP guidance, 2016-09-15 (singling out a language "is typically national origin discrimination"). California Civil Code 1632(b)(3) and (j) (lease translation before signing; the English governs). Decision 0053 seals the Rent Manager Primary Language in the vault.

Cohort, from the specification /mnt/project-files/architecture/localization/MultilingualMulticurrencySpec_2026-12-09_v01.md: AppFolio (resident picks Spanish; portal email follows), OPERA Cloud (profile language drives stationery; seven exchange types per currency), Mews (guest pays in home currency, property settles in its own), Sage Intacct (ending, average and historical rates with a CTA), Yardi Voyager (manual trial balance translation, Q3 2025).

## Decision

1. **Languages** (`locale.language`): BCP 47 tags with direction. English and Spanish are offered; Arabic, Chinese (Simplified), Vietnamese, Korean, Tagalog, French, Polish, Russian, Ukrainian, Albanian, Bengali, Hindi, Portuguese, Armenian and American Sign Language are known, so a person can name them, and are offered once their strings are approved. The same languages are offered at every door of every property.
2. **The person's choice** (`locale.preference`, `upp.locale.preference`): a primary and an optional secondary language (the owner's direction, 2026-12-09: primary and secondary language selectors on the resident card), set by the person (`self`, on Account) or by a team member at the person's spoken request (`team_at_request`, on the People card of the resident page), append-only, latest stands. Either may be a known language not yet offered; the door and messages use the first of the two that is offered, else English. Before sign-in, the device's choice (cookie) or the browser's Accept-Language. Never inferred; never filled from the vault.
3. **Reviewed catalog** (`locale.message`, `upp.locale.catalog`): gettext-style strings keyed by English source. A string is shown only when approved, and the database refuses an approval by the drafter or one using a prohibited glossary word (`locale.glossary`, seeded for Spanish from D15). The words of a translation never change; a new draft replaces it. No markup can enter through a translation (`msgstr !~ '[<>]'`). Approved strings load into memory per language and refresh when the catalog changes. Misses fall back to English and are counted.
4. **Translators' format**: .po import (every string arrives as a draft) and export. Machine drafts for the resident door ship in `upp/locale/po/es.po`; production loads them as drafts (`upp.locale.seed.load_drafts`). The demonstration approves them under a named demonstration reviewer, and that function refuses to run outside development and test.
5. **Formats** (`upp.locale.formats`): CLDR data via Babel for dates, times, numbers and money in the reader's language; English output is unchanged. Pages carry `lang` and `dir`.
6. **This PR translates** the shared frame, sign-in, and the resident door's frame, Home, Pay and Account (with a Language chooser). The rest of the resident door, the guest door, message templates with the D04 notice hold, and the team, owner, investor and vendor doors follow (specification §9).
7. **Currencies** (`fx.currency`, `fx.entity_currency`): ISO 4217 with minor units; each entity's functional and reporting currency (USD and USD when absent). The functional currency of an entity with postings is fixed.
8. **Rates** (`fx.rate`, `upp.fx.rates`): spot, average, closing and historical, append-only with source; the latest on or before the date; the inverse pair when only that is held; a rate older than seven days is refused.
9. **Foreign postings** (`fx.account_currency`, `fx.posting`, `upp.fx.service.post_foreign`): converted at the spot rate of the date, rounded to minor units; the ledger holds the functional amount and `fx.posting` the original. An account held in one foreign currency takes postings in that currency only.
10. **Revaluation** (`fx.revaluation`, `fx.revaluation_line`, `revalue`): every monetary foreign-currency account restated at the closing rate, the difference posted to Foreign exchange gain or loss (new chart account). A revaluation refuses an account with any posting that lacks its foreign amount.
11. **Translation** (`translate`, `fx.equity_history`): assets and liabilities at closing, income and expense at the average rate, equity and prior years' retained earnings at recorded historical amounts, and the cumulative translation adjustment. Reporting only; it posts nothing.
12. **Console**: `/team/currency` (feature `acct.currency`, VAE) and `/team/translations` (feature `comms.translations`, VAED; the Property Manager holds it so a fluent General Manager can review, D17 S-02).
13. **Guardrail**: `tests/test_locale.py` fails the build if any module outside the language, door and messaging layers reads `locale.preference` or the preference functions.

## Rulings held for the owner's veto

1. English and Spanish at launch; Arabic next (Michigan; inferred, not researched).
2. One language set at every property.
3. Machine translations are drafts until a reviewer other than the drafter approves them.
4. A notice needing action will be held without its approved translation; an emergency message never is (built with message templates).
5. English governs every translated lease and canon text.
6. A rate older than seven days is refused.
7. Revaluation posts the change from the last run and does not reverse the next day.
8. Paying in a guest's home currency waits on the payment processor's D16 §03 evaluation.
9. A primary or secondary language may be one the platform does not offer yet; it is recorded as the person said it, and the door uses the first of the two that is offered.

## Consequences

Every new template string is written as `{{ _("...") }}`, with markup kept outside the string. A feature that needs to know a person's language for anything other than the language of what they read must come back to this decision. If the fair housing protected class registry PR (migration 0054) merges first, this migration's `down_revision` becomes `0054`.
