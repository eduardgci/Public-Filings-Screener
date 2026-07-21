# Fixture provenance — READ BEFORE USING

**These fixtures are SYNTHETIC.** They are hand-built miniature replicas in the
shape of SEC `companyfacts` JSON (real tickers/CIKs, ~1–3KB vs. the hundreds of
KB of a real payload). The numeric values are illustrative and **unverified** —
they were NOT recorded from live SEC responses (sandbox network restrictions
prevented capture at build time).

Valid uses: testing client mechanics — caching, rate limiting, JSON parsing,
error handling, schema navigation.

**Prohibited use: reconciliation.** No value in these files may be cited as
filed data or used to verify metric computations (Phase 1 DoD's 5-name
reconciliation must run against live EDGAR data on the maintainer's machine).

To replace with real recorded fixtures, run the pipeline on an unrestricted
network (e.g. `python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN --live`)
and copy the cached payloads from data/raw/ into this directory (then update
this README and delete this warning).

## WP-2 additions (universe assembly)

**Also SYNTHETIC**, same caveats as above — this sandbox cannot reach
financialmodelingprep.com either, so FMP fixtures are hand-built against
FMP's *documented* stable-endpoint field names
(companyName/exchangeShortName/mktCap/isEtf/isFund/isAdr/isActivelyTrading),
unverified against a live response.

- `fmp_profile_common.json` — one ordinary NASDAQ common-stock profile
  record (list-of-one, per FMP's documented `/stable/profile` shape).
- `fmp_profile_adr.json` — one NYSE profile record with `isAdr: true`, for
  ADR-flag exclusion tests.
- `edgar_submissions_financial.json` — synthetic `submissions/CIK*.json`
  shape with `sic: "6022"` (state commercial bank), for the financials
  SIC-range exclusion test.
- `edgar_submissions_fpi.json` — synthetic submissions payload with a
  non-financial SIC but `"20-F"` in `filings.recent.form`, for the
  20-F/40-F half of the ADR/FPI exclusion test (independent of the isAdr
  flag path).
- `edgar_submissions_unknown_sic.json` — synthetic submissions payload with
  `sic: ""` (SEC's actual empty-string convention for unfiled SIC on some
  shell/new registrants), for the missing-SIC data-quality-surfacing test.

Same prohibition applies: do not cite these for reconciliation. Replace by
running `python -m src.universe.build` (or a scoped FMP/EDGAR call) on an
unrestricted network and copying real cached payloads in, once the maintainer's
laptop run has verified the real FMP field names match what fmp_client.py
assumes.

**FMP fixtures above (`fmp_profile_common.json`, `fmp_profile_adr.json`) are
DEAD as of WP-2b** — FMP was removed entirely (D11 revision, 2026-07-08, no
vendor keys anywhere). They are kept on disk only because `git rm` could not
complete in this sandbox (stale `.git/index.lock`, mount blocks unlink — see
LIMITATIONS.md "As of WP-2b"); nothing in `src/` imports them anymore. Slated
for removal once the lock is cleared on the maintainer's machine.

## WP-2b additions (free data stack: SEC exchange list, XBRL frames, prices)

**Also SYNTHETIC**, same caveats as above — this sandbox cannot reach
`sec.gov`, `stooq.com`, or Yahoo/yfinance endpoints either, so all fixtures
below are hand-built against each source's *documented* response shape,
unverified against a live response. All CIKs used (9999999910-9999999916)
are fake, chosen to be obviously out-of-range for any real SEC filer.

- `company_tickers_exchange_sample.json` — synthetic
  `company_tickers_exchange.json` payload (SEC's `fields`/`data` columnar
  shape) covering: an ordinary Nasdaq common-stock row, an OTC row (fails
  the exchange stage), a dual-class NYSE company (two tickers sharing one
  CIK — for the multi-class shares-summing test), a Nasdaq-listed
  warrant-suffix ticker, and a row with `exchange: ""` (unlisted/no
  exchange, normalizes to `None`).
- `xbrl_frames_shares_CY2026Q1I_sample.json` — synthetic XBRL frames
  response for the primary (most-recent-completed-quarter) shares-
  outstanding frame. Contains one single-class filer (CIK 9999999910) and
  one dual-class filer with two share-class facts under the same CIK (CIK
  9999999912, for the multi-class-summing + flagging test). Deliberately
  omits CIK 9999999913 so the one-quarter-fallback path has something to
  find.
- `xbrl_frames_shares_CY2025Q4I_sample.json` — synthetic fallback-quarter
  frame, contains only CIK 9999999913 (the one missing from the primary
  frame above) — for the "fall back one quarter" test.
- `stooq_quote_sample.csv` — synthetic Stooq `f=sd2t2ohlcv` CSV response
  with a valid quote, for the per-name Stooq-fallback-succeeds test.
- `stooq_quote_no_data_sample.csv` — synthetic Stooq CSV response in the
  documented "N/D" (no data) shape Stooq returns for delisted/unknown
  symbols — for the fallback-also-fails test (must return `None`, not a
  parse error or a garbage float).
- `edgar_submissions_operating_company.json` — synthetic submissions
  payload with a 10-Q filed well within the 18-month filer-history lookback
  window — for the "survives filer_type stage" test.
- `edgar_submissions_fund_pattern.json` — synthetic submissions payload,
  SIC 6726 (investment office/BDC), whose only recent 10-K is from
  2023-11-15 (well over 18 months before the fixture test's fetch date of
  2026-07-08) with N-CSR/N-Q filings in between — the canonical
  fund-not-operating-company pattern the filer_type stage is meant to
  catch. Also independently caught by the SIC 6726 stage (reits_bdcs) in
  this particular case, since exclusion stages run in order and reits_bdcs
  fires first — see `edgar_submissions_trust_pattern.json` below for a
  filer_type-only catch.
- `edgar_submissions_trust_pattern.json` — synthetic submissions payload,
  a non-6726, non-financial SIC (6792, oil royalty traders — a real SIC
  code commonly used by royalty trusts) with NO 10-K/10-Q anywhere in
  recent history at all (only 8-Ks) — demonstrates the filer_type stage
  catching a trust that the SIC-based stages alone would NOT catch (per
  WP-2b spec item 5's "this also catches most trusts").
- `edgar_submissions_malformed_filing_dates.json` — synthetic submissions
  payload where `filings.recent.form` and `filings.recent.filingDate` are
  mismatched lengths (2 forms, 1 date) — for the
  `has_operating_company_filing_since()` "cannot evaluate, return None"
  path, which must be surfaced as a data-quality note per the project's
  "never silently drop on missing/malformed data" convention, not
  excluded or silently treated as passing.

Same prohibition applies: do not cite these for reconciliation. Replace by
running `python3 -m src.universe.build` on an unrestricted network and
copying real cached payloads from `data/raw/` into this directory once a
live run has verified the real SEC/yfinance/Stooq response shapes match
what `exchange_client.py`/`frames_client.py`/`prices.py` assume.

## WP-3 additions (TTM stitching + metric library)

**Also SYNTHETIC**, same caveats and prohibition. WP-3's TTM/metric fixtures
are **built programmatically** in `tests/fixtures_ttm.py` (not stored as JSON
here) — hand-constructed `companyfacts`-shaped payloads that exercise
stitching mechanics: four-discrete-quarter tiling, YTD-ladder differencing,
`Q4 = FY − 9-mo` derivation, restatement preference, same-accession duplicate
tags, missing-quarter TTM gaps, fiscal-year-change / 52-53-week drift,
stub/transition periods, concept-freshness selection, and dei multi-class
share summing. Every value is illustrative and **must not** be cited for the
5-name reconciliation, which runs against live EDGAR on the maintainer's
machine (`python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN,DEMO,CALM --live`).

The real cached `companyfacts_*.json` in this directory (FIZZ/SMPL/HAIN) and
in `data/raw/companyfacts/` were used only to learn payload *shapes* while
building the stitcher — never copied in as labeled reconciliation fixtures.
