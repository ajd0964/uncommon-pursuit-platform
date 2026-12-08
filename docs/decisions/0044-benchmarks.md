# 0044. Industry and cohort benchmarks, variance and suggested improvements

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner asked that the platform "pull in industry benchmarks and cohort benchmarks to the system for analysis of our performance and suggest methods for improvement". Two pieces already stood: market comparables per property (decision 0035) and the KPI selector vs Budget, LY and Market (decision 0027). This decision builds on both and duplicates neither.

Trace: the owner's direction of 2026-12-08, and the benchmark source research of the same day (project files, `research/benchmarks/BenchmarkSourcesMemo_2026-12-08_v01.md`), which read each source's own page and records cost and licence terms as each page stated them. That research found that the joint IREM, NAA and BOMA Income/Expense IQ benchmark product has been retired on NAA's side (NAA product page, read 2026-12-08), so the platform does not depend on it.

## Decision

1. **Every benchmark figure is a dated, sourced reading** (migration 0041, schema `benchmark`, `upp.benchmark`). A reading names its source, metric, asset class (or all), region (US or a state), size band, statistic (median, mean, top or bottom quartile), value, the publisher's period, the day published, a citation (report, table or page) and a confidence: Confirmed (read from the source), Reported (secondhand) or Synthetic (demonstration). Peer figures the platform computes are marked Derived. Readings are never changed; a correction is a new reading. A figure with no citation, a future publication date or a value outside its metric's range is refused.
2. **Sources are on file with their terms.** The sources the research found are loaded with the migration, with their links, licence terms and cost as their pages stated them. A licensed source starts not held; its figures are refused, by the service and by a database trigger, until someone marks the licence held. Buying a licence is the owner's decision.
3. **Metrics are defined on the platform's terms** (`upp.benchmark.metrics`): occupancy, average rent, NOI margin, opex per unit in total and by line (payroll, management fee, repairs and maintenance, utilities, insurance, real estate taxes, marketing, contract services, administrative, other), turnover, delinquency, response time, review rating, and ADR and RevPAR for hospitality. Each property's own figure is measured from its records exactly as the definition says; a metric it cannot yet measure says what it is waiting for and is never shown as zero.
4. **Three benchmarks per metric.** Industry: the most specific fresh reading on file (asset class, then region, then size band; latest period among equals). Peer cohort: the median of the other properties of the same class in view. Local market: the property's comp set (decision 0035), for occupancy and rent.
5. **Variance and worth.** Each gap is shown against each benchmark. Where a gap is unfavorable, it is priced from the property's own figures: occupancy as open units at the benchmark rate times average rent times 12; rent as the gap times occupied units times 12; NOI margin as the gap times trailing revenue; opex as the per-unit gap times units; delinquency as one-time cash. Turnover, response time and ratings are not priced.
6. **Suggested improvements, ranked, decided by a person.** Each metric carries specific actions. Suggestions are ranked by worth: priced annual gaps first, then one-time cash, then unpriced. Each names the benchmark it rests on, with source, statistic, period and confidence. An action cites a canon standard only where the platform holds that standard as data (`governance.standard`), checked when the screen is drawn; today that is D02 v157 §06 for response time. A person accepts, defers or declines each suggestion with a note; decisions are kept, never changed, and a declined suggestion sinks to the end.
7. **Where it shows.** A Benchmarks tab on every property record; a portfolio Benchmarks page (gap by property, largest gaps across the portfolio, sources, loading figures, recent figures) in the rail under Insight; a Largest Gaps to Benchmark card on the portfolio overview; and a Benchmark Variance report in the reports library. Each property exports `<SC>_BenchmarkVariance_<date>_v01.csv` with every figure's source, period, confidence and citation.

## Access (decision 0040)

Two catalog features: `portfolio.benchmarks` (see the tab, the page and the card; Edit records a decision on a suggestion) and `portfolio.benchmark_sources` (Add loads figures and adds a source; Edit marks a licence held or not). Route guards cover `/team/benchmarks`, `/team/community/benchmarks` and the source and import routes. Grants: Principal and Asset Manager hold both; District Manager and Property Manager may see benchmarks and decide suggestions, and see sources without changing them. The dashboard widget `c.benchmarks` (Largest Gaps To Benchmark) follows `portfolio.benchmarks` View.

## Rulings held for the owner's veto

- Only Principal and Asset Manager may load figures or mark a licence held.

- A figure whose period ended more than two years ago is not compared.
- A peer median needs at least 3 peers.
- Gaps overlap (occupancy, rent and expense all move NOI), so they are ranked and never added into one total.
- An expense account is placed on a benchmark line by its name; accounts no keyword matches count under Other and still count toward total opex.
- Response time is measured as the median hours from report to first response, shown from 10 answered requests; turnover needs twelve months of lease history.

## Outside dependencies

Licensed feeds (Datacomp JLT, STR, NCREIF, Yardi Matrix, CoStar, J Turner ORA) are named items for the owner. The import path takes their figures by file today; an automated feed per source follows a licence. Nothing here depends on them.

## Demonstration data

The demonstration's manufactured housing benchmark figures are invented and marked Synthetic on every screen and in every export. The one multifamily figure, $7,981.42 total operating expense per unit (IREM Income/Expense IQ National Summary 2024, 2024 operating data), is published and marked Confirmed.
