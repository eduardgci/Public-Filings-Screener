# Fixture provenance — READ BEFORE USING

**These fixtures are SYNTHETIC.** They are hand-built miniature replicas in
the shape of each upstream source's *documented* response format (~1–3KB
versus the hundreds of KB of a real payload). The numeric values are
illustrative and **unverified** — they were not recorded from live
responses.

**Valid uses:** testing client mechanics — caching, rate limiting, JSON/CSV
parsing, error handling, schema navigation, and every stage's branching
logic.

**Prohibited use: reconciliation.** No value in these files may be cited as
filed data or used to verify that a computed metric is *correct*. Metric
verification has to run against live EDGAR data:

```bash
python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN,DEMO,CALM --live
```

The test suite is deliberately offline-only, so a green `pytest` run proves
the mechanics work — not that the live response shapes still match what the
clients assume. Those are different guarantees; see `LIMITATIONS.md`.

## SEC universe / exclusion fixtures

- `company_tickers_exchange_sample.json` — `company_tickers_exchange.json`
  payload (SEC's `fields`/`data` columnar shape) covering: an ordinary
  Nasdaq common-stock row, an OTC row (fails the exchange stage), a
  dual-class NYSE company (two tickers sharing one CIK, for the multi-class
  shares-summing test), a Nasdaq-listed warrant-suffix ticker, and a row
  with `exchange: ""` (unlisted, normalizes to `None`).
- `edgar_submissions_financial.json` — `submissions/CIK*.json` shape with
  `sic: "6022"` (state commercial bank), for the financials SIC-range
  exclusion test.
- `edgar_submissions_fpi.json` — non-financial SIC but `"20-F"` present in
  `filings.recent.form`, for the ADR/FPI exclusion test.
- `edgar_submissions_unknown_sic.json` — `sic: ""` (SEC's actual
  empty-string convention for unfiled SIC on some shell/new registrants),
  for the missing-SIC data-quality-surfacing test.
- `edgar_submissions_operating_company.json` — a 10-Q filed well within the
  18-month filer-history lookback window, for the "survives filer_type
  stage" test.
- `edgar_submissions_fund_pattern.json` — SIC 6726 (investment office/BDC)
  whose only recent 10-K is well over 18 months old, with N-CSR/N-Q filings
  in between: the canonical fund-not-operating-company pattern. Also caught
  independently by the SIC 6726 stage, since exclusion stages run in order
  and `reits_bdcs` fires first.
- `edgar_submissions_trust_pattern.json` — a non-6726, non-financial SIC
  (6792, oil royalty traders — commonly used by royalty trusts) with no
  10-K/10-Q anywhere in recent history, only 8-Ks. Demonstrates the
  `filer_type` stage catching a trust the SIC-based stages alone would not.
- `edgar_submissions_malformed_filing_dates.json` — `filings.recent.form`
  and `filings.recent.filingDate` at mismatched lengths, for the
  `has_operating_company_filing_since()` "cannot evaluate, return None"
  path. That case must be surfaced as a data-quality note, never silently
  excluded or silently passed.

All CIKs invented for these fixtures (9999999910–9999999916) are
deliberately out-of-range for any real SEC filer.

## Market-layer fixtures

- `xbrl_frames_shares_CY2026Q1I_sample.json` — XBRL frames response for the
  primary (most-recent-completed-quarter) shares-outstanding frame. Contains
  one single-class filer and one dual-class filer with two share-class facts
  under the same CIK (multi-class summing + flagging test). Deliberately
  omits one CIK so the one-quarter-fallback path has something to find.
- `xbrl_frames_shares_CY2025Q4I_sample.json` — the fallback-quarter frame,
  containing only the CIK missing from the primary frame above.
- `stooq_quote_sample.csv` — Stooq `f=sd2t2ohlcv` CSV with a valid quote,
  for the per-name Stooq-fallback-succeeds test.
- `stooq_quote_no_data_sample.csv` — Stooq's documented "N/D" (no data)
  shape for delisted/unknown symbols, for the fallback-also-fails test:
  must return `None`, not a parse error or a garbage float.

## TTM stitching fixtures

TTM and metric-library fixtures are **built programmatically** in
`tests/fixtures_ttm.py` rather than stored as JSON here. They are
`companyfacts`-shaped payloads that exercise stitching mechanics:
four-discrete-quarter tiling, YTD-ladder differencing, `Q4 = FY − 9-mo`
derivation, restatement preference, same-accession duplicate tags,
missing-quarter TTM gaps, fiscal-year-change / 52–53-week drift,
stub/transition periods, concept-freshness selection, and `dei` multi-class
share summing.

The `companyfacts_*.json` files in this directory (FIZZ, SMPL, HAIN) are
small real cached payloads, kept only so the stitcher's schema navigation is
tested against genuine SEC structure. Their *values* are still not
reconciliation evidence — the same prohibition above applies.
