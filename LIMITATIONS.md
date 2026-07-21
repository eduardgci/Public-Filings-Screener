# Limitations

**Screens lie.** Any run of this pipeline is a point-in-time snapshot of a
mechanical filter over public SEC filings — it is not a backtest, has no
track record, and makes no performance claims. "Survived every gate" means
"cleared a handful of conventional value/quality cutoffs," nothing more;
"top N by composite score" means "ranked highest on an equal-weight,
no-information-prior score," not "recommended." Nothing produced by this
repo is investment advice. Thresholds in `config/thresholds.yaml` are
declared dials, not objective truths — every dial's rationale is written
inline as a comment in that file, not hidden elsewhere.

This file is organized by pipeline stage, followed by a cross-cutting
summary at the end.

## Universe assembly and the free data stack

Universe assembly runs entirely on SEC's own endpoints
(`company_tickers_exchange.json`, `submissions/`, XBRL `frames`) plus
yfinance/Stooq for price — see README's "Provenance" table and
`methodology.md` § WP-2b for the full mechanics. No paid data vendor is
used anywhere. This section records the precision/coverage tradeoffs that
all-free stack implies.

- **ADR/FPI detection rests on a single signal:** 20-F/40-F filing
  history. 20-F/40-F is close to definitional for FPI
  status, so the expected coverage gap is small, but it is unverified
  against a live universe run — spot-check recommended once real data is
  available. Any FPI that (for whatever reason) doesn't carry 20-F/40-F in
  its recent EDGAR filing history would no longer be caught by this
  pipeline at all.
- **ETF/fund detection is inferred, not a registry lookup.** SIC 6726
  catches most BDCs/investment offices; the new 18-month filer-history
  check (no 10-K/10-Q in the trailing 18 months) catches most other
  funds/trusts (which file N-CSR/N-Q/N-PORT instead). This is a heuristic
  proxy for "is this an operating company," not an authoritative
  registry-backed fund/ETF flag. Known edge cases:
  - A genuine operating company with an unusually thin or gapped filing
    history (e.g. recently reinstated after a filing delinquency) could be
    misclassified as non-operating.
  - SEC's `filings.recent` array covers roughly the most recent ~1000
    filings or one year (whichever is larger); an issuer with unusually
    high filing volume could have that window not reach back the full 18
    months, which reads as "no qualifying filing found" (excluded) rather
    than "couldn't evaluate" (surfaced, not excluded) — the two cases are
    not distinguished without pulling paginated full filing history, which
    this pipeline does not do.
  - Genuine ETFs that happen to have filed a 10-K/10-Q for an unrelated
    reason in the lookback window would not be caught by this stage (SIC
    6726 remains the primary catch for that case).
- **Market cap is assembled from two free-but-unofficial data hops**
  (shares from SEC XBRL frames, price from yfinance/Stooq) rather than read
  from a single vendor-computed field. Each hop has its own missing-data
  path (surfaced via data-quality notes and `market_cap=None`, never
  guessed), so there are several independent ways a given row's market cap
  can legitimately end up `None`.
- **Shares outstanding is a snapshot, not always the true latest.** The
  "most recent completed quarter, fall back one quarter" policy means a
  name's shares count can be up to roughly 6 months stale relative to the
  as-of date in edge cases (fell out of the primary frame, fallback quarter
  still not fully populated for late filers). This is disclosed via the
  `shares_frame_used` column, not hidden.
- **Multi-class shares are summed, not decomposed.** `is_multi_class_shares`
  flags a row whose shares outstanding are a sum across cover-page share
  classes; `universe.csv` does not currently break out the per-class
  figures (that would require a wider `universe.csv` schema).
- **yfinance and Stooq are free-but-unofficial** (D11's own language):
  neither offers an SLA, and both are more prone to schema drift or
  throttling than a paid vendor API. `_extract_yfinance_close()` and
  `parse_stooq_csv()` are isolated per the project's "one function absorbs
  schema risk" convention, but a live run is the only way to confirm the
  assumed response shapes still hold.
- **The test suite never touches the network.** Every test runs against
  synthetic fixtures with mocked HTTP (`responses`) and a fake/injectable
  yfinance downloader. A green `pytest` run therefore proves the pipeline's
  mechanics, not that the live SEC/yfinance/Stooq response shapes still
  match what the clients assume. The pipeline has been run end-to-end
  against live endpoints, but schema drift at any upstream source is
  something only a fresh live run will reveal.

## TTM stitching and the metric library

Full mechanical detail lives in `methodology.md`; this section is the
limitations-specific summary.

- **Every metric definition is a stated assumption, not a fact.** EBIT =
  reported operating income (not pretax+interest); EBITDA = EBIT + D&A;
  total debt excludes operating/finance leases (except the two documented
  lease-inclusive fallback tags, flagged when they fire); ROIC's NOPAT uses
  a **flat 21% assumed tax rate**, not each company's actual effective rate
  (carried alongside as an informational field). Any of these could
  reasonably be defined differently — see `methodology.md`'s A-* assumption
  list — and none is tuned to a target output.
- **Two P/E columns exist on purpose and can diverge.** `trailing_pe`
  (EPS-based) and `trailing_pe_mcap` (market-cap-based, the gate-facing
  figure per the D5 amendment) are share-count-consistent in different ways;
  a material gap between them on any name is itself diagnostic (share-count
  drift, EPS rounding, or a one-time item) and is a hand-audit flag, not
  something this repo resolves automatically.
- **~600 of 1,112 survivors are "rescue tier"** — their shares outstanding
  were missing from the SEC XBRL frames endpoint at universe-build time, so
  market cap is instead computed from `dei:EntityCommonStockSharesOutstanding`
  in `companyfacts` directly. A rescue name can fail admission (dei tag
  absent, no stored price, or computed cap outside the D1 band) and still
  have its non-cap-dependent metrics (margins, FCF, leverage, ROIC)
  computed — only price-dependent metrics go null for a non-admitted rescue
  name.
- **The 5-name reconciliation (FIZZ, SMPL, HAIN, DEMO, CALM) is not a
  20-name or 50-name reconciliation.** It verified TTM stitching mechanics
  and surfaced 4 real bugs (all fixed, see `methodology.md`), but a 5-name
  sample cannot rule out every possible XBRL edge case in a 1,112-name
  universe — the Tier-B audit findings below are exactly that: edge cases a
  5-name sample didn't catch, found later by reading survivors against their
  actual filings.
- **Balance-sheet staleness is guarded; TTM-flow staleness is separately
  guarded, more narrowly.** `BALANCE_SHEET_STALENESS_DAYS` (550d) protects
  debt/cash/equity instants. A *different*, 120-day guard
  (`src/screen/data.py::is_flow_stale`) protects only the specific flows the
  screen gates consume (net income feeding `trailing_pe_mcap`, interest
  expense feeding `interest_coverage`). How many names this catches varies
  run to run. Any other stale flow feeding an un-gated metric (e.g. FCF
  yield, ROIC) is not covered by either guard.

## Screen stage: gates, funnel, composite, sensitivity

- **The cap-floor sensitivity sweep understates true sensitivity to a lower
  floor.** `market_cap.floor_usd` is applied upstream during universe
  assembly; a name below whatever floor a run used was never assigned a
  market cap or fundamentals-derived metrics for that run, so the sweep in
  `output/sensitivity_<date>.md` can only re-filter names that already
  cleared that floor — it cannot re-admit anyone. Disclosed in the
  sensitivity output itself, not just here.
- **Leverage and interest-coverage gates are computed but not applied**
  (`null` thresholds in v1 config, by design) — every name is
  recorded `not_applied` for these two, not a silent pass. Leverage is
  judged qualitatively during hand-audit/deep-dive instead.
- **A survivor's composite score can be built from as few as 1 of 4
  components** (`n_components_available`, carried per row) — a name scored
  on fewer components is not distinguished from a fully-scored one in the
  headline rank, only in that carried count. Sort/filter on
  `n_components_available` before treating two nearby ranks as comparable.
- **`screen_results.csv`/`metrics.csv` are a mechanically ranked audit
  queue, not investment conclusions** — nothing in this repo's automated
  pipeline judges whether a survivor is a real opportunity or a screen
  false positive. That's exactly what the Tier-B audit findings below, and
  the on-demand Phase 4 deep-dive, exist to catch.

## Pipeline integrity: known false-positive categories

Hand-checking gate-survivors against their actual SEC filings surfaced
several categories of mechanical false positive — cases where a name clears
every gate for reasons that have nothing to do with being a good business.

One of these is now fixed at the source. The rest are **detected and
flagged**, per name, in `screen_results.csv`'s `integrity_flags` /
`integrity_notes` columns and in the top-N spreadsheet.

| Category | What goes wrong | Status |
|---|---|---|
| Proxy-statement data pollution | A DEF 14A pay-versus-performance XBRL fact leaks into the TTM net-income stitch, fabricating an unrealistically low P/E | **Fixed.** Fact extraction is restricted to 10-K/10-Q and amendments (`src/fundamentals/ttm.py`), so non-statement XBRL can no longer enter a metric. Payloads that contained such facts still raise `proxy_data_present` as an advisory |
| Tax-line P/E manufacture | A one-time tax benefit or valuation-allowance release creates an illusory single-digit P/E | Flagged `tax_benefit_earnings` when TTM net income exceeds pretax income |
| Implausible ratios | An impossible gross margin or a near-zero P/E indicates a broken input rather than a cheap company | Flagged `implausible_gm` / `implausible_pe` |
| Dual-class market-cap error | Market cap depends on combining every listed share class; getting it wrong understates cap and overstates cheapness | Flagged `dual_class_mcap` when two or more listed tickers share the issuer's CIK |
| Non-operating instrument scored as an operating company | A contingent-value right or similar security with no real revenue passes gates on garbage inputs | Flagged `thin_revenue` when TTM revenue is at or near zero |
| Pending M&A | A name under a signed cash-merger agreement trades at deal price; the "discount" is deal risk, not mispricing | Flagged `pending_ma` when a **merger proxy** (DEFM14A/PREM14A/DEFM14C/PREM14C) was filed in the last 400 days |

**How `dual_class_mcap` is detected — and what it still misses.** The flag
fires when two or more tickers in the assembled universe share one CIK
(GOOG/GOOGL, LEN/LEN-B). That comes from SEC's own ticker-to-CIK map, which
the pipeline already downloads, and it is the only reliable signal
available.

Two approaches that do *not* work, documented so nobody re-attempts them:
the XBRL **frames** endpoint returns a single cover-page shares fact per
entity, so counting facts there almost never detects a second class; and
**`companyfacts`** strips the dimensional (`ClassOfStockAxis`) breakdown
entirely, so multiple same-date facts in that payload are restatements
across filings, not share classes. Resolving classes from XBRL directly
would require parsing raw instance documents, which this pipeline does not
do.

What the ticker-based signal misses: a company whose second class is
**unlisted** (privately held super-voting stock is common) has only one
ticker, so nothing fires — yet its market cap may still be understated if
the unlisted class is excluded from the share count. Absence of this flag
is weak evidence, not proof of a single-class issuer.

**`pending_ma` is target-side only.** It looks for merger *proxies* —
the company asking its own shareholders to approve a merger. S-4 is
deliberately excluded: it registers deal consideration and is normally
filed by the acquirer, whose price is not deal-pinned. Including S-4
flagged roughly 29% of survivors, mostly identifying buyers rather than
targets. The 400-day window matters too: `filings.recent` can reach back
years, so an unbounded check keeps firing on deals that closed long ago.

**Flags never exclude a name.** They do not change gate outcomes, the
composite score, or rank. This is deliberate: every check above is a
heuristic, and a heuristic that silently drops rows costs real candidates
for reasons the reader cannot see. The pipeline surfaces; the person
decides.

The corollary is that **a flag still requires you to go read the filing.**
`pending_ma` fires on a deal that may have already closed or been
terminated; `thin_revenue` fires on a genuine pre-revenue operating
company as readily as on a CVR. Treat a flag as "verify this before
trusting the multiple," not as a verdict.

Equally, **an unflagged name is not a verified name.** These checks catch
recognizable shapes of failure, not every possible one. Anyone reading
`screen_results.csv` directly, rather than a reviewed top-N table, should
still expect artifacts that no flag caught.

## Phase 3/4 scope

The intended workflow is: the automated pipeline produces a numbers-only
top-N table (`output/top10_numbers_<date>.xlsx`), nothing judged past that.
Any deeper look — a one-pager or follow-up note on a specific name — is a
manual step a person does afterward on demand; it is not something the
pipeline does automatically, and no name is "rejected" just for not being
flagged. Two things follow from this:

- **A name not appearing in the top N, or appearing but never flagged for
  a deep dive, has not been rejected** — it simply hasn't been looked at
  past its raw numbers. Names just outside the cutoff in particular may be
  perfectly good candidates that just missed it.
- **Integrity flags narrow where to look; they do not replace looking.**
  The flags described above catch recognizable failure shapes, but a
  deep-dive on any survivor should still assume the raw multiple is
  unverified until re-checked against the filing itself.

## New metric caveat: revenue growth

`revenue_growth_ttm_yoy` requires tiling 4 contiguous quarters ending ~1
year before the current TTM anchor — deliberately quarter-tiling only, no
annual+ytd or annual-only fallback (those anchors are ambiguous a year
back). It will read **undefined, not zero or guessed**, for a recent IPO,
a name with a fiscal-year change spanning that window, or any filer whose
quarterly history has a gap there. `revenue_growth_fy_yoy` (latest full FY
vs. prior FY) is more robust but still requires ≥2 fiscal years on file.
Both were not part of the original 5-name reconciliation spot-check —
spot-check a few real values against filings before leaning on them for
anything beyond an eyeball comparison.

## Cross-cutting summary

- **Screens lie**: any run is a point-in-time snapshot, not a backtest, no
  performance claims, no investment advice.
- **Thresholds are declared dials**, with the rationale for each one
  written inline in `config/thresholds.yaml` — not discovered truths.
- **The test suite is offline by design.** Every "not exercised against
  live data" note above describes the state of the *test suite*, not a
  limitation of the code — `pytest` passing proves mechanics, not that
  upstream response shapes are unchanged. The pipeline does run end-to-end
  against live endpoints; re-verify your own output after each fresh run
  (new universe pull, new prices), since all three upstream sources can
  drift without notice.
- **Nothing here is pre-computed for you.** This repo ships the pipeline,
  not any particular run's results. Numbers you get are only as current as
  the run that produced them.
