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

This file is organized by when each limitation was introduced (earlier
work packages' limitations still apply unless a later section says
otherwise) so the reasoning stays auditable, followed by a cross-cutting
summary at the end.

## As of WP-1

- No universe assembly, TTM stitching, metrics, gating, or scoring exist yet.
  This work package covers SEC EDGAR fetch + on-disk cache only.
- The EDGAR client fetches `companyfacts` as-filed; it does not yet interpret,
  stitch, or validate the XBRL facts inside (that's WP-3/WP-4).
- Cache is keyed by CIK + fetch date: a name refetched later the same UTC day
  reuses the same-day cache even if SEC has since amended the filing intraday
  (rare, but noted for completeness — cache freshness is date-granularity,
  not request-granularity).

## As of WP-2

- **Universe assembly + D9 exclusions exist; TTM stitching, metrics, and
  screening/ranking do not** (WP-3 onward).
- **FMP field names are unverified against a live response.**
  `src/universe/fmp_client.py` was built against FMP's *documented*
  `/stable/profile` and `/stable/stock-list` field names
  (`companyName`, `exchangeShortName`, `mktCap`, `isEtf`, `isFund`, `isAdr`,
  `isActivelyTrading`) because this sandbox cannot reach
  `financialmodelingprep.com`. The parsing is isolated in `parse_profile()`
  so a schema mismatch found on the maintainer's live run is a one-function fix, but
  until that live run happens, this is a documented assumption, not a
  verified fact.
- **The ticker-class heuristic for units/warrants/preferreds is a
  supplement, not authoritative.** It only catches delimited ticker suffixes
  (`.WS`, `-U`, `-PRA`, etc.) or explicit keywords in the company name — see
  `methodology.md` § WP-2 for the exact patterns and the false-positive
  tradeoff. Some real non-common instruments with undelimited tickers may
  slip through; this should be spot-checked against the live universe run.
- **No minimum time-on-exchange filter for OTC-uplisted names** (the maintainer's
  call, 2026-07-08): a name that uplisted to NYSE/Nasdaq yesterday is
  included on the same footing as one that's been listed for decades. This
  is a deliberate scope decision, not an oversight — adding a recency filter
  would require a new config dial, out of WP-2's scope.
- **Dual-class companies can appear as multiple rows** in `universe.csv`
  (one per listed share class that independently clears the filters) —
  again the maintainer's call, not a defect; downstream WPs consuming `universe.csv`
  should be aware a company may have 2+ rows.
- **Unknown SIC and missing market cap are surfaced, not resolved.** Rows
  with unfiled/unknown SIC skip the SIC-based exclusion stages (financials/
  REITs/BDCs/SPACs) entirely rather than being guessed at, and are flagged
  in the data-quality section of the funnel summary for manual review — see
  `output/universe_funnel_summary.txt` after a run.
- **As-of dating is pipeline-run-time, not point-in-time-verified per
  source.** All three data sources (SEC ticker list, FMP profile, EDGAR
  submissions) are fetched in the same run and stamped with one `as_of`
  date; they are not independently verified to reflect the exact same
  moment in time (e.g. FMP's market cap could reflect an earlier/later
  intraday snapshot than EDGAR's most recent filing).
- **Not exercised end-to-end against live data in this sandbox.** All WP-2
  tests run against synthetic fixtures with mocked HTTP (`responses`
  library) — the `python3 -m src.universe.build` command has not been run
  against real SEC/FMP endpoints from this environment. Live verification
  is the maintainer's to do (see README "Runtime note").

## As of WP-2b (D11 revision: fully free data stack, no vendor keys)

FMP has been removed entirely. Universe assembly now runs on SEC's own
endpoints (`company_tickers_exchange.json`, `submissions/`, XBRL `frames`)
plus yfinance/Stooq for price — see README's "Data sources" table and
`methodology.md` § WP-2b for the full mechanics. This section records the
precision/coverage tradeoffs the switch introduces, on top of (not instead
of) the WP-2 limitations above, which still apply except where superseded
below.

- **ADR/FPI detection lost a redundant signal.** WP-2 had two independent
  paths (FMP `isAdr` flag OR 20-F/40-F filing history); WP-2b has only
  20-F/40-F filing history. 20-F/40-F is close to definitional for FPI
  status, so the expected coverage gap is small, but it is unverified
  against a live universe run — spot-check recommended once real data is
  available. Any FPI that (for whatever reason) doesn't carry 20-F/40-F in
  its recent EDGAR filing history would no longer be caught by this
  pipeline at all.
- **ETF/fund detection is now inferred, not a vendor flag.** SIC 6726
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
    is out of WP-2b scope.
  - Genuine ETFs that happen to have filed a 10-K/10-Q for an unrelated
    reason in the lookback window would not be caught by this stage (SIC
    6726 remains the primary catch for that case).
- **Market cap now depends on two additional free-but-unofficial data
  hops** (shares from SEC XBRL frames, price from yfinance/Stooq) instead
  of one vendor-computed field. Each hop has its own missing-data path
  (surfaced via data-quality notes and `market_cap=None`, never guessed),
  but the number of places a single row's market cap can end up `None`
  has gone up, not down, versus the FMP `mktCap` field.
- **Shares outstanding is a snapshot, not always the true latest.** The
  "most recent completed quarter, fall back one quarter" policy means a
  name's shares count can be up to roughly 6 months stale relative to the
  as-of date in edge cases (fell out of the primary frame, fallback quarter
  still not fully populated for late filers). This is disclosed via the
  `shares_frame_used` column, not hidden.
- **Multi-class shares are summed, not decomposed.** `is_multi_class_shares`
  flags a row whose shares outstanding are a sum across cover-page share
  classes; `universe.csv` does not currently break out the per-class
  figures (would require a wider schema change, out of WP-2b scope).
- **yfinance and Stooq are free-but-unofficial** (D11's own language):
  neither offers an SLA, and both are more prone to schema drift or
  throttling than a paid vendor API. `_extract_yfinance_close()` and
  `parse_stooq_csv()` are isolated per the project's "one function absorbs
  schema risk" convention, but a live run is the only way to confirm the
  assumed response shapes still hold.
- **Not exercised end-to-end against live data in this sandbox.** All
  WP-2b tests run against synthetic fixtures with mocked HTTP (`responses`
  library) and a fake/injectable yfinance downloader — `python3 -m
  src.universe.build` has not been run against real SEC/yfinance/Stooq
  endpoints from this environment (this sandbox blocks `sec.gov`,
  `stooq.com`, and Yahoo endpoints). Live verification is the maintainer's to do.
- **`src/universe/fmp_client.py` and its tests/fixtures could not be
  removed from this sandbox.** `git rm` failed with `index.lock: Operation
  not permitted` — the mount blocks unlinking `.git/index.lock`. Nothing in
  `src/` imports this module anymore (verified by grep), so it is dead code
  sitting in the tree, not a live dependency; removal is pending the maintainer
  clearing the lock on his machine. See `tests/fixtures/README.md`'s note
  on the same files.

## As of WP-3 / WP-3b (TTM stitching + metric library)

Full mechanical detail lives in `methodology.md` §§ "WP-3" and
"Post-reconciliation amendments"; this section is the limitations-specific
summary.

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

## As of WP-5 (screen: gates, funnel, composite, sensitivity)

- **The cap-floor sensitivity sweep understates true sensitivity to a lower
  floor.** `market_cap.floor_usd` is applied upstream during universe
  assembly; a name below whatever floor a run used was never assigned a
  market cap or fundamentals-derived metrics for that run, so the sweep in
  `output/sensitivity_<date>.md` can only re-filter names that already
  cleared that floor — it cannot re-admit anyone. Disclosed in the
  sensitivity output itself, not just here.
- **Leverage and interest-coverage gates are computed but not applied**
  (`null` thresholds in v1 config, by the maintainer's design) — every name is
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

## Pipeline integrity: known false-positive categories — not yet fixed in code

Hand-checking gate-survivors against their actual SEC filings (outside this
automated pipeline) is a useful QA step, and doing that on a real universe
surfaced several categories of mechanical false positive the screen does
not currently catch on its own. These are **disclosed, not silently
patched** — a survivor can clear every gate and still be one of these:

| Category | What goes wrong |
|---|---|
| Proxy-statement data pollution | A DEF 14A pay-vs-performance XBRL fact leaks into the TTM net-income stitch, fabricating an unrealistically low P/E |
| Dual-class market-cap error | The screen can use a single share class's market cap when a company has multiple listed classes, understating true market cap and overstating cheapness |
| Tax-line P/E manufacture | A one-time tax benefit or valuation-allowance release can create an illusory single-digit P/E |
| Non-operating instrument scored as an operating company | A contingent-value right or similar non-operating security with no real revenue can pass every gate on garbage inputs |
| Pending M&A | A name trading under a signed cash-merger agreement has a deal-pinned price, not a value mispricing, but nothing in the gates currently flags this |

These are candidates for future pipeline fixes (filter non-10-K/10-Q filing
types out of the fundamentals stitch; ratio sanity bounds so an impossible
GM/P-E routes to core-missing instead of ranking; dual-class market-cap
handling; a pending-M&A flag) rather than one-off patches, but **none of
these are implemented yet** — anyone reading `screen_results.csv` directly,
rather than a curated top-N table, should expect to find names like these
and verify manually before trusting the raw multiple.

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
- **The false-positive categories above are only found by reading filings
  by hand** — the numbers-only pipeline stage would not, by itself, catch
  any of them. Anyone doing a manual deep-dive on a survivor should assume
  the raw multiple is unverified until re-checked against the filing.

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
- **Live-network steps need to be run on a machine with real internet
  access.** This pipeline was built and tested in a sandboxed environment
  that could not reach `sec.gov`, `stooq.com`, or Yahoo/yfinance endpoints,
  so every "not exercised end-to-end against live data" note above
  (universe assembly, market layer) describes the state of the *test
  suite*, not a fundamental limitation of the code. Run `src.universe.build`
  and the rest of the pipeline live once, on a normal machine, before
  trusting the output, and re-verify after any future re-run (new universe
  pull, new prices).
- **`src/universe/fmp_client.py` is dead code in the tree** — nothing in
  `src/` imports it (verified by grep). It's left in place rather than
  removed; delete it yourself if you'd rather not carry it.
