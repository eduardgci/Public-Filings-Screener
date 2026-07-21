# Methodology

This file documents the mechanical *how* for every stage of the pipeline.
The *why* behind each threshold's value is a judgment call the person
running the pipeline makes and records for themselves — see the inline
comments in `config/thresholds.yaml`, where every dial states its own
rationale. This file does not defend or choose thresholds; it only
documents how the code applies whatever values are in that config.

## WP-2 / WP-2b: Universe exclusion mechanics (record of *how*, not *why*)

The exclusion rationale itself (D9) is a judgment call left to whoever
configures a run. What follows documents the mechanical classification rules
`src/universe/exclusions.py` uses to apply D9 — recorded here per the WP-2
spec so the SIC→category map and ticker heuristics are on the record and
auditable, not buried in code comments only.

**WP-2b (D11 revision, 2026-07-08)**: the pipeline moved to a fully free
stack with no vendor keys. Two mechanical changes to *how* two of the D9
exclusions are detected (the underlying D9 policy — which categories get
excluded — is unchanged):

- **ETF/fund detection**: no vendor profile flag. SIC 6726 (already a
  `reits_bdcs`-stage exclusion) plus a new **filer-history check**: an
  issuer with no 10-K/10-K-A/10-Q/10-Q-A filed
  in the trailing 18 months is excluded as a non-operating-company filer
  (funds/trusts file N-CSR/N-Q/N-PORT instead of 10-K/10-Q). This is a new
  pipeline stage, `filer_type`, positioned after `adrs_fpis` and before
  `market_cap`.
- **ADR/FPI detection**: 20-F/40-F filing history is the **sole**
  mechanism, with no vendor flag as a second signal. See "Precision
  consequences of the free stack" below.
- **Market cap**: computed rather than read from a vendor field —
  shares outstanding (SEC XBRL frames, cover-page `dei:EntityCommonStockSharesOutstanding`)
  × price (yfinance batch, Stooq per-name fallback) — see "Market cap
  computation" below.

### SIC code → exclusion category map

| SIC range/code | Category | Exclusion config flag |
|---|---|---|
| 6000–6499 | Financials (banks, credit unions, other depository/non-depository institutions) | `exclusions.financials` |
| 6500–6599 | Real estate (incl. REITs) | `exclusions.reits_bdcs` |
| 6798 | REITs (explicit SIC code, called out separately from the 6500–6599 range because it doesn't numerically fall inside it) | `exclusions.reits_bdcs` |
| 6726 | Investment offices / BDCs | `exclusions.reits_bdcs` |
| 6770 | Blank checks (SPACs / shells) | `exclusions.spacs_shells` |

Boundaries are exact and tested (`tests/test_exclusions.py`): SIC 6499 is
financials, SIC 6500 is not financials but is real estate — the two ranges
are adjacent and non-overlapping by construction.

### Exclusion order (first rule that fires wins)

1. **Exchange / common-stock-only** — must be NYSE, NYSE American, or
   Nasdaq; a ticker-class heuristic (below) catches units/warrants/preferreds
   the SIC/filer-history checks below don't reliably catch. (WP-2b: the
   fund/ETF check moved to the new `filer_type` stage, #6 below.)
2. **Financials** (SIC 6000–6499)
3. **REITs / real estate / BDCs** (SIC 6500–6599, 6798, 6726 — SIC 6726
   independently catches most BDCs/investment offices before `filer_type`
   would need to)
4. **SPACs / shells** (SIC 6770)
5. **ADRs / FPIs** — 20-F/40-F present in the issuer's recent EDGAR filing
   history (`data.sec.gov/submissions/CIK{10d}.json`, `filings.recent.form`).
   Sole mechanism as of WP-2b (see "Precision consequences" below).
6. **Filer-type (non-operating-company filer)** — WP-2b, new: no
   10-K/10-K-A/10-Q/10-Q-A filed in the trailing 18 months
   (`filings.recent.form` + `filings.recent.filingDate`, parallel arrays).
   Catches funds/trusts that file N-CSR/N-Q/N-PORT instead. 18 months is a
   hardcoded constant in
   `src/universe/exclusions.py` (`FILER_HISTORY_LOOKBACK_MONTHS`), not a
   config dial — same category as the SIC range boundaries, a mechanical
   fact about the check rather than a D1-D9 threshold.
7. **Market-cap band** (D1: $100M–$500M, inclusive of both endpoints) —
   WP-2b: market_cap is now shares outstanding (SEC XBRL frames) × price
   (yfinance/Stooq), computed only for stage-1-6 survivors (never priced
   for the full raw universe — see "Market cap computation" below).

`exclusion_reason` in `universe.csv` records only the first stage that
excluded a row — a bank-SIC name trading OTC is recorded as `exchange`, not
`financials`, since the exchange check runs first.

### Filer-history operating-company check (WP-2b, stage `filer_type`)

`IssuerSubmissionInfo.has_operating_company_filing_since(cutoff)`
(`src/universe/sic_lookup.py`) scans `filings.recent.form` for any of
`10-K`, `10-K/A`, `10-Q`, `10-Q/A` whose parallel `filingDate` falls on or
after the cutoff (fetch date minus 18 months). Three outcomes:

- **True** (has a qualifying recent filing) → survives this stage.
- **False** (recent filing history exists but no qualifying form/date) →
  excluded, `exclusion_reason` names the 18-month window.
- **None** (missing or malformed filing-date history — e.g. `form` and
  `filingDate` arrays of different lengths) → **not excluded on this basis
  alone**; surfaced as a data-quality note per the project's standing
  "never silently drop on missing data" rule.

SEC's `filings.recent` array covers roughly the most recent ~1000 filings
or one year (whichever is larger), per the documented submissions schema —
sufficient for an 18-month lookback in the overwhelming majority of cases.
An unusually high-filing-volume issuer could in theory have `recent` not
reach back 18 months, which would read as **False** (no qualifying form
found in the array) rather than **None** (the array is present, just
doesn't contain a match) — noted as a known edge case in LIMITATIONS.md
rather than specially detected, since reliable detection would require the
paginated full filing history (out of WP-2b scope).

### Market cap computation (WP-2b)

Market cap = shares outstanding × price, computed only for names that
already survived stages 1–6 (spec: "never price the full ~7,000-name
list").

**Shares outstanding** (`src/fundamentals/frames_client.py` +
`src/market/shares.py`): one call to the SEC XBRL frames API
(`data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY{yyyy}Q{q}I.json`)
returns the cover-page shares fact for every filer in that quarter — not
one call per issuer. Policy:
- Use the most recently **completed** calendar quarter as of the run date
  (not the in-progress quarter, which would be sparse).
- A CIK missing from that frame falls back exactly one quarter.
- A CIK still missing from both is recorded with `shares=None`, surfaced
  as a data-quality note, never guessed.
- **Dual-/multi-class issuers**: where the frames response does carry more
  than one fact for a CIK, the share counts are summed and the row is
  flagged `is_multi_class_shares=True` in `universe.csv`. In practice this
  is rare — the frames endpoint returns a single fact per entity on
  essentially every issuer — so **do not rely on this flag to identify
  dual-class companies**. The screen stage detects them instead from
  multiple listed tickers sharing one CIK (see "Integrity flags" below and
  LIMITATIONS.md).
- The frame actually used (e.g. `CY2026Q1I` vs. a fallback quarter) is
  recorded per row in `universe.csv`'s `shares_frame_used` column.

**Price** (`src/market/prices.py`): yfinance batch download is the primary
source (one call for the whole survivor-ticker batch); Stooq's per-name CSV
endpoint (`stooq.com/q/l/?s={symbol}.us&f=sd2t2ohlcv&e=csv`) is the
per-name fallback for any ticker yfinance didn't return usable data for.
Every price row carries `source` (`"yfinance"` or `"stooq"`) and `as_of`
(the price observation date) — recorded per row in `universe.csv`'s
`price_source`/`price_as_of` columns. Ticker mapping
(`src/market/ticker_mapping.py`): SEC's dot-delimited class suffix (e.g.
`BRK.B`) maps to yfinance's hyphen convention (`BRK-B`) and Stooq's
lowercase-hyphen-plus-market-suffix convention (`brk-b.us`).

### Precision consequences of the free stack (WP-2b)

- **ADR/FPI**: detection rests on 20-F/40-F filing history alone, with no
  second independent signal. 20-F/40-F is close to definitional for FPI
  status (FPIs that don't elect to file as domestic filers must use one of
  these forms), so the practical coverage gap is expected to be small — but
  a single-signal check is a real, disclosed reduction in redundancy,
  recorded here and in LIMITATIONS.md rather than asserted away.
- **ETF/fund**: inferred rather than read from a registry — SIC 6726 plus
  the 18-month filer-history check. That check is a heuristic proxy for "is
  this an operating company," not an authoritative fund/ETF
  classification — see LIMITATIONS.md for
  edge cases (e.g. newly-listed operating companies with a thin filing
  history, or high-filing-volume issuers whose `recent` array doesn't reach
  back 18 months).

### Ticker-class heuristic (units / warrants / preferreds)

The SIC 6726 and filer-history checks do not reliably flag single-issuer
warrant, unit, or preferred share classes that still trade as ordinary
equity symbols (they may well have normal SIC codes and 10-K/10-Q filing
histories, since the issuing company itself is an operating company even
if this particular instrument isn't common stock). `is_non_common_by_heuristic()`
in `src/universe/exclusions.py` supplements those checks with a
**conservative, delimiter-required** pattern match:

- **Warrants**: ticker ends in a delimiter (`.`, `-`, or `/`) followed by
  `W` or `WS` (e.g. `.WS`, `-W`); or the company name contains the word
  "warrant(s)".
- **Units**: ticker ends in a delimited `.U`, `-U`, `/U` suffix; or the
  company name contains "unit(s)".
- **Preferreds**: ticker ends in a delimited `.PR`, `-PR`, `/PR` (optionally
  followed by a series letter, e.g. `-PRA`); or the company name contains
  "preferred" or a "% cum[ulative]" coupon notation.

The delimiter requirement is deliberate: an **undelimited** suffix (e.g.
`ABCWS`, `UUUU`) is NOT flagged, because plenty of real common-stock
tickers end in the same letters coincidentally. This trades a small amount
of recall (some real warrant/unit tickers that omit the delimiter slip
through) for avoiding false positives that would wrongly exclude legitimate
common stock — tested explicitly in `tests/test_exclusions.py`
(`test_ticker_class_heuristic_does_not_false_positive_on_plain_tickers`).
This heuristic is not authoritative and should be spot-checked against the
real universe run; it is a supplement to, not a replacement for, the
SIC/filer-history checks above.

### Row-level policy calls (fixed policy, not config dials)

- **Dual-class shares**: each listed share class that independently clears
  the exchange+cap filters is kept as its own row in `universe.csv` — no
  collapsing to one row per company.
- **OTC-uplisted names**: included if currently listed on NYSE/NYSE
  American/Nasdaq, regardless of how recently the uplisting occurred. No
  minimum time-on-exchange filter (would require a new config dial, out of
  WP-2 scope).

### Missing/unknown data handling

- **Unknown SIC** (EDGAR returns `""` or the field is absent): the row is
  **not** excluded on the SIC-based stages (financials/REITs/BDCs/SPACs)
  since there's nothing to classify — but it is flagged `sic_unknown=True`
  and listed in the data-quality section of the funnel summary
  (`output/universe_funnel_summary.txt`) for manual review. It can still be
  excluded by other stages (exchange, ADR, filer-type, market cap) that
  don't depend on SIC.
- **Unevaluable filer-history** (WP-2b): a row whose EDGAR filing-date
  history is missing or malformed (e.g. `form`/`filingDate` parallel arrays
  of different lengths) is **not** excluded on the filer-type stage alone —
  `has_recent_operating_filing=None` is surfaced in the data-quality notes,
  same "never silently drop" treatment as unknown SIC.
- **Missing market cap**: same treatment — not excluded on the cap-band
  gate alone, surfaced in the data-quality notes instead. (WP-2b: this now
  also covers the case where shares outstanding or price couldn't be
  fetched, not just a missing vendor field.)
- **Multi-class shares summed** (WP-2b): a surviving row whose shares
  outstanding were summed across more than one XBRL cover-page share class
  is flagged `is_multi_class_shares=True` and listed in the data-quality
  notes — informational, not an exclusion basis.
- **Fetch failures** (EDGAR submissions or price request fails after
  retries): the row is retained in `universe.csv` with
  `exclusion_stage=fetch_failure` rather than silently dropped — every
  ticker in `company_tickers_exchange.json` produces exactly one row in the
  output, per the "never silently skip an issuer" convention carried over
  from WP-1. (WP-2b: a price-fetch failure for a stage-1-6 survivor is
  recorded as a fetch-failure note but does NOT flip the row to
  `exclusion_stage=fetch_failure` — the row is retained with
  `market_cap=None` and evaluated normally by the market_cap stage's
  existing "missing, not excluded on this basis alone" rule, consistent
  with how a missing SIC or missing filer-history is handled.)

---

## WP-3: TTM stitching + metric library (record of *how*, not *why*)

Fundamentals come only from SEC XBRL `companyfacts` (D11). No vendor-precomputed
ratio is ever trusted. This section documents the mechanical choices and the
accounting assumptions that could change a number; the *thresholds* those
numbers are later judged against remain the operator's (division of labor).

### TTM stitching (`src/fundamentals/ttm.py`)

- **Quarter decomposition.** A fiscal year is decomposed into four discrete
  quarters. A directly-filed ~3-month fact is used as-is; otherwise a quarter
  is derived by differencing that year's year-to-date ladder (Q1, 6-mo, 9-mo,
  FY) — which is exactly the "annual − old quarters" rule for `Q4 = FY − 9-mo`.
  TTM is the sum of the four most-recent *contiguous* quarters.
- **Fallback order** when four quarters cannot be tiled: (1) `annual_plus_ytd`
  = last full-year annual + newest interim YTD − prior-year same-period YTD;
  (2) `annual_only` when the newest data point is itself a fiscal-year end.
  If none anchors, TTM is `None` with a stated reason (`ttm_gap`) — never a
  guess. The method used is recorded on every figure.
- **Restatements.** For one logical period `(start, end)` filed in multiple
  accessions, the value from the **most recently filed** accession is used and
  every superseded value is recorded as a restatement. Never averaged.
- **Duplicate tags.** Two *different* values for the same concept and period
  within the **same accession** are a true duplicate: surfaced, and the period
  is left unresolved for that concept — never averaged, never arbitrarily
  picked.
- **Fiscal-year changes & 52/53-week years.** Periods are classified by day
  span with tolerances (quarter 80–100 d, year 340–380 d) and contiguity is
  checked date-to-date, so shifted fiscal ends and 53-week (14-week quarter)
  years tile correctly. A stub/transition period (non-standard span) is
  surfaced in the data-quality report, never folded into a quarter.
- **Concept freshness.** For each line item a *priority list* of us-gaap tags
  is tried, and the result with the **newest period end** wins (ties broken by
  priority). This defeats the post-ASC-606 stale-tag trap (e.g. `Revenues`
  going dormant while `RevenueFromContractWithCustomerExcludingAssessedTax`
  carries current data). A genuine value conflict between two tags at the same
  period end is surfaced, not averaged. Tag priority lists live in
  `src/metrics/tags.py`.
- **Input staleness.** If a contributing line item's period end lags the
  primary TTM period (revenue/NI/CFO) by >120 days (a tag the filer stopped
  reporting, e.g. a net-cash company that no longer files `InterestExpense`),
  it is flagged in the per-name data-quality report rather than silently
  combined into a ratio.

### Metric definitions and assumptions (`src/metrics/library.py`)

Every metric row carries provenance: the us-gaap/dei tag(s), accession
number(s), and period end that produced it. The following are **assumptions**
— documented here, flagged on the affected rows, and listed in the WP-3
hand-off report. Any of them could reasonably be set differently in a later
audit; none is fitted to a target output.

- **A-PE — Trailing P/E** = price ÷ GAAP diluted TTM EPS (D5, original). Undefined
  and recorded (not gated) when EPS ≤ 0 (D6). Price is the frozen close (see
  A-PRICE); EPS is quarter-stitched `EarningsPerShareDiluted`. Note: summing
  quarterly diluted EPS can differ marginally from a recomputed full-year
  diluted EPS because of share-count drift and per-quarter rounding — accepted
  at the screen stage (GAAP, not normalized). **Superseded as the gate-facing
  figure by the D5 amendment** (`trailing_pe_mcap`, see "Post-reconciliation
  amendments" below); this metric (`trailing_pe`) is retained unchanged as the
  cross-check column.
- **A-PRICE — price source.** `universe.csv` carries `price_source`/`price_as_of`
  but **not** the close value itself, so the price is joined from the frozen
  price store `data/raw/prices/prices_<date>.json` produced by the universe
  run (WP-2c). This is a data-plumbing choice, not a modelling one; it does not
  change which names get metrics (a name with no stored price gets its
  price-dependent metrics recorded as null-with-reason, and — for a rescue name
  — is recorded as un-priceable, never dropped).
- **A-DEBT — total debt** = `LongTermDebtNoncurrent` + `LongTermDebtCurrent` +
  short-term borrowings (`ShortTermBorrowings`/`DebtCurrent`); or the combined
  `LongTermDebt` tag when that split is absent. **Excludes** operating/finance
  lease liabilities (post-ASC-842) for cross-name comparability, EXCEPT the
  documented, flagged deviation in the "Post-reconciliation amendments" section
  below (fix 2: lease-inclusive fallback tags, flagged "may include finance
  leases" on the rows they resolve). A name with no debt tag filed is treated
  as debt *unknown* (null + surfaced) UNLESS it has *never* filed any debt tag
  across its whole history, per fix 4 (A-DEBT2) below — see amendments section.
- **A-NETDEBT — net debt** = total debt − cash & equivalents
  (`CashAndCashEquivalentsAtCarryingValue`, cash-only; short-term investments
  excluded). **EV** = market cap + net debt.
- **A-EBIT — EBIT** = reported operating income (`OperatingIncomeLoss`), not
  pretax + interest, so it is not contaminated by non-operating items.
- **A-EBITDA — EBITDA** = EBIT + D&A (`DepreciationDepletionAndAmortization`
  and synonyms). Undefined (recorded) when D&A is unfiled.
- **A-ROIC — ROIC** = NOPAT ÷ invested capital, where **NOPAT = EBIT × (1 −
  assumed tax rate)** with a **stated flat assumption of 21%** (US federal
  statutory), and **invested capital = total debt + stockholders' equity −
  cash**. The 21% is deliberately a flat comparability assumption, flagged on
  every ROIC row; the per-name *effective* tax rate is reported alongside as an
  informational input for the Phase-3 hand-audit, not used in the number. This
  is an assumption, not a config dial.
- **A-INT — interest coverage** = EBIT ÷ |interest expense|. When only a *net*
  interest line (`InterestIncomeExpenseNet`) is filed and it is negative (net
  interest income), the magnitude may understate gross interest expense — this
  case is flagged.
- **Ratios with non-positive denominators** (EV/EBIT on EBIT ≤ 0, net
  debt/EBITDA on EBITDA ≤ 0, FCF conversion on NI ≤ 0, etc.) are computed where
  arithmetically defined but **flagged "not meaningful"**, or returned
  null-with-reason where the denominator makes the ratio undefined — never
  silently gated away (division of labor: record, don't judge).
- **FCF** = CFO − capex. Capex tag priority handles filers that report under
  `PaymentsToAcquireOtherPropertyPlantAndEquipment` etc. (e.g. HAIN).
- **5-yr GM σ** = population standard deviation of up to five fiscal years of
  annual gross margin (D3 fallback applied per year, flagged). Defined only
  with ≥2 years.

### RESCUE set (tier-b: market cap null in `universe.csv`)

~600 survivors reached WP-3 with `market_cap` null because their shares were
missing from the XBRL *frames* endpoint at universe-build time. For these,
`src/metrics/build.py` extracts `dei:EntityCommonStockSharesOutstanding` from
`companyfacts` (summing share classes and flagging multi-class, mirroring the
frames-based summing in `src/market/shares.py`), prices it from the frozen
price store, computes market cap, and applies the **D1 cap band from config**.
This is **universe-membership completion** (the same D1 band already applied to
tier-a names), **not** a screen gate. A rescue name is either admitted, or its
non-admission reason is recorded (dei tag absent — e.g. some dual-class filers
like CENT whose cover-page shares are dropped from `companyfacts`; no stored
price; or computed cap outside the D1 band). Non-cap-dependent metrics (margins,
FCF, leverage, coverage, ROIC, GM stability) are still computed for a
non-admitted rescue name; only market-cap-dependent metrics (P/E, EV/*, FCF
yield) are recorded null-with-reason. Nothing is silently dropped.

---

## Post-reconciliation amendments

A 5-name hand reconciliation (FIZZ, SMPL, HAIN, DEMO, CALM) against as-filed
statements is part of this project's QA process: pick a handful of real
tickers, stitch their TTM figures with this pipeline, and compare by hand
against the actual filings. Running that check surfaced 4 metric-library
bugs (fixed below, WP-3b) plus one open decision (D5-b, resolved and folded
into the config as D5-AMENDED). All four fixes are additive fallback/guard
logic — no existing default-path
behavior changed, and all 223 pre-existing tests pass unmodified alongside the
new fixture-based test cases added for each fix.

**1. Interest-expense sign (HAIN case, reconciliation note (f)).**
`us-gaap:InterestIncomeExpenseNet` and `InterestExpenseNet` are **credit-
balance** concepts: under XBRL sign convention, a filed net EXPENSE arrives as
a *negative* value (HAIN: computed −51,412 vs. filed net expense 51,253).
`src/metrics/tags.py` now marks these two concepts in
`INTEREST_CREDIT_BALANCE_CONCEPTS`. When `stitch_ttm_multi` resolves the
interest-expense slot to one of them, `build_bundle` (`src/metrics/library.py`)
negates the value to expense convention and records a note
("net-of-interest-income; sign normalized") carried through to
`interest_coverage`'s flags. Pure debit-balance expense tags (`InterestExpense`,
`InterestExpenseNonoperating`, `InterestAndDebtExpense`) are **not** negated —
unchanged from pre-fix behavior. `interest_coverage` = EBIT ÷ |interest
expense| now consumes the corrected sign.

**2. Balance-sheet staleness guard + extended debt tag list (HAIN case,
reconciliation notes (h)/(i)).** HAIN stopped filing `LongTermDebtNoncurrent`/
`LongTermDebtCurrent` after FY2023 (last instant 2023-06-30) and migrated to
combined debt+finance-lease concepts
(`LongTermDebtAndCapitalLeaseObligations{,Current}`); using the stale pure
tags overstated computed debt by ~$280M of EV. Two independent changes:

  - **Staleness guard** (`src/fundamentals/ttm.py`, `latest_instant`): a new
    `stale_reference` / `stale_days` (default `BALANCE_SHEET_STALENESS_DAYS =
    550`, ~18 months) parameter rejects any instant-fact candidate whose
    `period_end` is more than `stale_days` older than the name's latest
    filing period (the newest resolved period end among revenue/net
    income/CFO/operating income). A rejected candidate is skipped in favor of
    the next concept in the priority list; if every candidate for a slot is
    stale, the slot resolves to `None` with `InstantValue.stale = True` and a
    note — **flagged and treated as UNKNOWN, never used silently.**
    `src/metrics/library.py::build_bundle` supplies `stale_reference` to every
    balance-sheet `latest_instant` call (debt × 4 slots, cash, equity).
    Surfaced in the per-name DQ report's "Stale inputs" section
    (`src/metrics/dq.py`).
  - **Extended debt tag list** (`src/metrics/tags.py`):
    `DEBT_LONGTERM_NONCURRENT` and `DEBT_LONGTERM_CURRENT` each gained
    `LongTermDebtAndCapitalLeaseObligations{,Current}` as a lower-priority
    fallback (tried only when the pure tag is absent or rejected as stale).
    This is a **documented deviation** from assumption A-DEBT's ex-lease total-
    debt definition: `total_debt()` attaches a "may include finance leases"
    flag whenever a `tags.DEBT_MAY_INCLUDE_LEASES` concept is the one that
    actually resolved a debt component. HAIN's corrected total debt via this
    path: 549,184 (current, `LongTermDebtAndCapitalLeaseObligationsCurrent`) +
    312 (LT, `LongTermDebtAndCapitalLeaseObligations`) = **549,496**, matching
    the reconciliation record's expected figure from HAIN's Q3-FY26 10-Q.

**3. D&A tag gap (DEMO case, reconciliation note (d)).** DEMO files D&A under
the bare `us-gaap:Depreciation` concept (FY25: 451,523) rather than any of the
combined D&A concepts. `tags.DEPR_AMORT` gained `Depreciation` as the lowest-
priority fallback (tried only when `DepreciationDepletionAndAmortization`,
`DepreciationAmortizationAndAccretionNet`, and `DepreciationAndAmortization`
are all absent), restoring `ebitda()` for names like DEMO that report this way.

**4. A-DEBT2 — never-filed debt ⇒ total debt = 0 (DEMO case, reconciliation
note (j)).** DEMO has **never** filed any debt-instrument instant concept in
its companyfacts history (confirmed against the filing text: no borrowings).
Under the pre-fix A-DEBT convention ("no debt tag filed ⇒ unknown, not zero"),
this left EV permanently null for exactly the debt-free companies the screen
is built to find. `src/fundamentals/ttm.py::any_instant_ever_filed` checks
whether ANY fact exists under ANY concept in `tags.ALL_DEBT_CONCEPTS`,
anywhere in the raw companyfacts history — deliberately ignoring staleness/
`as_of` filtering, so it only fires for a name that has genuinely never
carried the concept (never conflated with fix 2's "filed once, now stale"
case, which stays `unknown`). `build_bundle` records the result as
`FundamentalBundle.debt_never_filed`; `total_debt()` returns `(0.0, ...,
["no_debt_tags_ever_filed", ...])` when it is set, making EV = market_cap −
cash computable. The flag is a **documented deviation, not a silent
assumption**: it is carried through `enterprise_value`'s (and every metric
that consumes `total_debt`/`net_debt`) `flags`, appears in the corresponding
`__note` column of `metrics.csv` (via `src/metrics/build.py::build_row`), and
is written unconditionally to the per-name DQ report's notes section so the
Phase-3 hand-audit re-checks every name this fires for.

**5b. Composite score direction note.** Two of the four D8 composite
components are stated as "inverted" (`gm_stability_inverted`,
`net_leverage_inverted`): `src/screen/composite.py` implements this by
ranking on the negated raw value (`-gm_stddev_5y`, `-net_debt_ebitda`) so
all four components share one direction convention before rank-normalizing
(higher rank-percentile = better on every component). This is a plumbing
choice equivalent to any other inversion method (e.g. `1/x` or `max - x`);
documented here because the composite's numeric internals aren't otherwise
visible outside `screen_results.csv`'s `component_*_rank` columns.

**5. D5 amendment — gate-facing trailing P/E redefined (decision D5-b,
resolved 2026-07-08).** The reconciliation's EPS-based trailing P/E
(price ÷ TTM diluted-EPS-by-quarter-sum) is **share-count-biased**: summing
independently-filed quarterly diluted EPS drifts materially from a
share-count-consistent figure when the share count moves during the TTM
window (SMPL: −1.19 EPS-summed vs. −1.13 via the identity, after a ~9%
buyback). Per the amended D5, the **gate-facing** trailing P/E is now
`trailing_pe_mcap` = market_cap ÷
TTM GAAP net income (share-count-consistent by construction — both numerator
and denominator reflect the same point-in-time share count baked into
`market_cap`), undefined when net income ≤ 0 (same D6 convention as the
EPS-based figure). The original EPS-based `trailing_pe` is **retained
unchanged** as a cross-check column, not replaced — a material divergence
between the two on any name is itself diagnostic (share-count drift, EPS
rounding, or a one-time item) and is surfaced for the hand-audit rather than
resolved automatically. `src/metrics/reconcile.py`'s harness prints both
figures for every name (plus an explicit "D5 P/E cross-check" line) so a
divergence is visible at reconciliation time, not just in `metrics.csv`.

---

## Screen stage (WP-5): gates, funnel, composite, sensitivity

`src/screen/` applies the D2/D4-D7 gates and the D8 composite score to
whatever `data/processed/metrics.csv` the metrics-build stage produced, and
writes
`data/processed/screen_results.csv` + `output/funnel_<date>.md` +
`output/sensitivity_<date>.md`. DIVISION OF LABOR: this stage applies gates
and ranks mechanically from `config/thresholds.yaml`; it does not choose a
threshold, judge a company, or rank finalists by opinion. Everything below
documents *how*, not *why* — the *why* (each dial's value) is a judgment
call for whoever runs the pipeline, recorded as comments in that config
file.

### Why this stage recomputes a `FundamentalBundle` instead of only reading `metrics.csv`

`metrics.csv` persists every scalar D-register metric with provenance, but
two gate inputs were never written to a column because they were transient
inside the WP-3 metrics-build run:

1. **`market_cap` itself.** Only ratios that consume it (`trailing_pe_mcap`,
   `enterprise_value`, `fcf_yield`) are persisted; the underlying dollar
   figure — needed directly by the market-cap-band sensitivity sweep — is
   not a column.
2. **Per-fiscal-year FCF history.** D7's "positive FCF in a majority of the
   last 3 fiscal years" gate input (`FundamentalBundle.fcf_history`) exists
   only inside `src/metrics/build.py`'s run and was never persisted.

`src/screen/data.py::build_screen_inputs` closes both gaps by replaying the
same frozen inputs (`data/raw/companyfacts/` cache, `data/processed/universe.csv`,
the frozen price store `data/raw/prices/prices_<date>.json`) through the
same functions that produced `metrics.csv` in the first place
(`src/metrics/library.py::build_bundle`, `src/metrics/build.py::rescue_market_cap`).
This is deterministic re-derivation from data that is already frozen by an
earlier stage — not a new fetch, and `load_companyfacts` is always called
with `client=None` here, so a cache miss returns `None` (recorded as
`load_note`, row retained) rather than reaching the network. Verified: the
recomputed `core_ok` population (936 true / 176 false) matches
`metrics.csv`'s `core_ok` column exactly.

### Gate-facing flow staleness (closes a real gap in the balance-sheet-only guard)

`src/fundamentals/ttm.py`'s staleness guard (`BALANCE_SHEET_STALENESS_DAYS`
= 550d) only rejects stale **balance-sheet instants** (debt, cash, equity).
It does not — and by design cannot, since it is a different code path — 
catch a stale **TTM flow** input (e.g. interest expense, net income) whose
`period_end` lags the name's primary/anchor period. `metrics.csv` can and
does contain gate-relevant numbers built on such stale flows: verified
against a full run, `trailing_pe_mcap`'s net-income input was >120 days
stale for a handful of names and `interest_coverage`'s interest-expense
input was >120 days stale for several more — none of which carried any flag
in `metrics.csv` itself.

`src/screen/data.py::is_flow_stale` (same 120-day threshold
`src/metrics/dq.py` already uses for DQ surfacing, applied here specifically
to gate-consumed flows) and `flow_anchor` (newest period_end among the three
resolved core inputs) implement the check; `src/screen/gates.py`'s
`gate_valuation_pe` and `gate_interest_coverage` call it before trusting
`trailing_pe_mcap`/`interest_coverage`'s numeric value for gating purposes.
A stale-flow gate input is treated as **unavailable** (gate fails with a
stated staleness reason), exactly like a missing tag — never used silently.

### Gates (D2, D4/D5-AMENDED, D7)

All five gates read their threshold from `config/thresholds.yaml` only
(`src/screen/gates.py` never hardcodes a dial). A `NULL` gate INPUT (metric
undefined, unresolvable, or stale-per-above) makes that gate **FAIL** with a
stated reason — never a silent pass. A core-missing row (revenue/net_income/
cfo unresolvable, or companyfacts absent from the frozen cache) fails every
*applied* gate with the core-missing reason.

- **`gross_margin`** — `gross_margin_ttm >= gross_margin.min` (D2).
- **`valuation_pe`** — `trailing_pe_mcap < valuation.pe_max` (D4/D5-AMENDED:
  the gate-facing P/E is `trailing_pe_mcap`, market_cap ÷ TTM GAAP net
  income — **not** the EPS-based `trailing_pe` cross-check column). Subject
  to the stale-flow guard above.
- **`fcf`** — three D7 sub-conditions, all required: TTM FCF (CFO − capex)
  `> 0`; TTM CFO `> 0`; FCF positive in a **majority** of the last
  `fcf_gate.lookback_years` (3 in v1) fiscal years, using the recomputed
  `fcf_history`. If fewer than `lookback_years` fiscal years of history
  exist, the majority-positive sub-condition is **unavailable** (gate fails,
  never a silent pass on incomplete history).
- **`leverage`** — `net_debt_ebitda <= fcf_gate.leverage_ceiling_net_debt_ebitda`.
  **NULL in the v1 config** ⇒ this gate is **not applied to any name** this
  run (`passed=None`, rendered `not_applied`, distinct from both pass and
  fail — including for core-missing rows, since the gate isn't being
  applied to anyone regardless of core status). `net_debt_ebitda` is still
  computed and carried in `screen_results.csv` for every resolvable name, so
  a future config revision turns the gate on without a code change.
- **`interest_coverage`** — `interest_coverage >= fcf_gate.interest_coverage_min`.
  Same NULL-in-v1/`not_applied` treatment as leverage. The stale-flow guard
  still applies to the carried value even while the gate itself is inert, so
  the value is trustworthy the moment the gate is turned on.

A name **survives** iff it passes every gate that IS applied (leverage and
interest_coverage excluded from that check in v1, since neither is applied
to anyone).

### Integrity flags (`src/screen/integrity.py`)

Runs after gating, over every row. Emits `integrity_flags` and
`integrity_notes` into `screen_results.csv`; changes nothing else — not
gate outcomes, not the composite, not rank.

Detection rules, all applied to already-computed values:

- `implausible_gm` — `gross_margin_ttm` outside `[-1.0, 1.0]`. Above 1.0 is
  arithmetically impossible; below -1.0 means cost of revenue exceeds twice
  revenue. Either way an input is wrong, not the company.
- `implausible_pe` — `trailing_pe_mcap` strictly between 0 and 3.0.
  Negative P/E is excluded from this rule: negative earnings are already
  handled by D6, and are not the "suspiciously cheap" shape being detected.
- `tax_benefit_earnings` — TTM `net_income > pretax_income`, i.e. income
  tax was a net benefit (valuation-allowance release or similar).
- `negative_equity` — book equity below zero.
- `thin_revenue` — TTM revenue at or below $1M while core inputs still
  resolve: the shape of a contingent-value right or similar non-operating
  instrument rather than an operating company.
- `dual_class_mcap` — two or more listed tickers share the issuer's CIK in
  the assembled universe (the reliable signal), or `is_multi_class_shares`
  is set on the universe row (the frames-based signal, which rarely fires).
  Note that `companyfacts` cannot resolve share classes: the API strips the
  `ClassOfStockAxis` dimension, so repeated same-date facts there are
  restatements across filings rather than separate classes.
- `pending_ma` — S-4, S-4/A, DEFM14A or PREM14A present in the issuer's
  recent EDGAR form history, read from the frozen submissions cache (this
  stage stays offline).
- `proxy_data_present` — the name's `companyfacts` payload contained
  non-statement XBRL, which fact extraction filtered out (see below).

Thresholds here are detection bounds for arithmetic impossibility, not
screening opinions, so they are module constants rather than
`config/thresholds.yaml` dials — changing one changes what gets reviewed,
never what passes a gate.

### Source-form filtering (`src/fundamentals/ttm.py`)

`extract_facts` accepts facts only from `10-K`, `10-K/A`, `10-Q`, `10-Q/A`.
`companyfacts` aggregates XBRL from every filing type an issuer submits,
and since the SEC's pay-versus-performance rule, DEF 14A proxies carry
us-gaap-tagged figures for periods that do not correspond to the financial
statements. Because de-duplication prefers the most recently *filed* value
for a period, a proxy fact filed after the 10-Q could otherwise supersede
the real figure and be stitched into TTM net income.

8-K is excluded as well: earnings-release exhibits carry preliminary,
often non-GAAP figures that a later 10-Q/10-K supersedes.

A fact carrying no `form` at all is kept — SEC payloads occasionally omit
it, and absence of evidence is not evidence of contamination.

### Funnel accounting (`src/screen/funnel.py`)

Per-stage pass/fail/not-applied counts, from universe survivors (1,112) →
core-resolved/core-missing → each gate → final survivors, written to
`output/funnel_<date>.md`. Every excluded name's failing gate(s) are
recorded in `screen_results.csv` (`failing_gates` column), never dropped.

### Composite score (D8, `src/screen/composite.py`)

Equal-weight, rank-normalized over the four D8 components (`fcf_yield`,
`roic`, `gm_stddev_5y` inverted, `net_debt_ebitda` inverted), computed **only
over gate survivors** (the population the percentile ranks are relative to).
Each component is independently rank-normalized to a percentile in `[0, 1]`
(1 = best; ties get the average percentile of their tie block). A survivor
missing one or more components is scored from whichever components ARE
available (never imputed) — `n_components_available` is carried in
`screen_results.csv` so a name scored from 3 of 4 components is
distinguishable from one scored on all 4. A survivor missing every component
is not ranked (`composite_rank` empty, reason implicit in the missing
`component_*` columns). Ties are broken deterministically: score descending,
then ticker ascending — the score itself is never adjusted for likability.

### Sensitivity (D8, `src/screen/sensitivity.py`)

One-at-a-time sweeps around `gm_min`, `pe_max`, and `market_cap_floor_usd`
using the grid already declared in `config/thresholds.yaml`
(`composite_score.sensitivity.dial_nudges`) — reports survivor-count and
top-20 composite-rank overlap vs. the v1-config baseline. Numbers only, no
recommendation on which value is correct.

**Cap-band caveat (disclosed, not resolved here):** `market_cap.floor_usd`
is a D1 **universe-membership** dial applied upstream (WP-2/WP-3) — a name
below the floor was excluded, or failed rescue-tier D1-band admission,
before ever reaching this stage, and this stage cannot re-run universe
assembly (no network access, frozen commit). The floor sweep here is
therefore a post-hoc filter on names that already have a recovered
market_cap; it **understates** true sensitivity to a lower floor, since
names between a lower floor and $100M were never assigned a usable
market_cap or had P/E/FCF-yield/EV metrics computed against it in the
frozen data. This directional bias is stated in `output/sensitivity_<date>.md`
itself, not just here.

### Reproduce

```bash
python3 -m src.screen.run
```

Reads `data/processed/metrics.csv` + cached companyfacts + the frozen price
store; no network access. Writes `data/processed/screen_results.csv`,
`output/funnel_<date>.md`, `output/sensitivity_<date>.md`,
`output/screen_config_snapshot.yaml` (exact config used), and
`output/screen_run_summary.txt`. `--skip-sensitivity` speeds up iteration
(the DoD run must include the sensitivity sweep).
