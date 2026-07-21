# Public Filings Screener

[![tests](https://github.com/eduardgci/Public-Filings-Screener/actions/workflows/tests.yml/badge.svg)](https://github.com/eduardgci/Public-Filings-Screener/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A fully free, no-vendor-key pipeline that pulls thousands of U.S. equities
straight from SEC filings, mechanically filters them on gross margin,
valuation, free cash flow, leverage, and interest coverage, and ranks the
survivors — so the top of the list is a workable starting point for
research, not a finished stock pick. Not investment advice; see
[Disclaimer](#disclaimer).

## What this is

A stock screener that computes every number itself from SEC EDGAR filings
— no Bloomberg, no FactSet, no paid data vendor anywhere in the pipeline.
Give it a universe (currently U.S. common stock, $100M–$500M market cap —
just a config value, not a fixed feature) and it will: assemble the
eligible list, stitch trailing-twelve-month financials straight out of the
XBRL filings, apply a handful of quality/value gates (margin, valuation,
cash flow), rank what's left with an equal-weight composite score, and
hand back a short numbers-only table for a human to look at. It does not
pick stocks, does not backtest, and does not decide anything past "here
are the top N, ranked, with their numbers" — a person looks at that table
and decides whether any name is worth a closer read.

This repository ships the pipeline itself, not any particular run's
output. Clone it, point it at SEC's public data, and it builds its own
universe, its own fundamentals, and its own ranked list from scratch —
nothing here is pre-computed or pre-filtered for you.

## What you get when you run it

A full run against real data writes everything below to `output/` (none of
it is committed to this repo):

- A funnel from the raw universe (tens of thousands of SEC-listed tickers)
  down through exclusions, resolved fundamentals, and the applied gates, to
  a short list of survivors.
- A numbers-only top-N table (ticker, revenue growth, gross margin,
  valuation multiples, FCF yield, ROIC, leverage) for the highest-ranked
  survivors by composite score.
- Per-ticker data-quality notes wherever a figure couldn't be computed
  cleanly, so gaps are visible rather than silently guessed.

Nothing past that table is automatic — the pipeline doesn't decide winners
or write a thesis. It hands back ranked numbers; what you do with them is
up to you. See [Limitations](#limitations) for the categories of mechanical
false positive to watch for — a name clearing every gate is not the same
as a name worth buying.

## Provenance

Fully free data stack, no vendor keys anywhere:

| Data | Source | Client |
|---|---|---|
| Base universe list + exchange | SEC `company_tickers_exchange.json` | `src/universe/exchange_client.py` |
| SIC code + filing history | SEC `submissions/CIK{10d}.json` | `src/universe/sic_lookup.py` |
| Shares outstanding | SEC XBRL frames (`dei/EntityCommonStockSharesOutstanding`) | `src/fundamentals/frames_client.py` + `src/market/shares.py` |
| Price | yfinance (batch), Stooq (per-name fallback) | `src/market/prices.py` |
| Fundamentals | SEC XBRL `companyfacts` | `src/fundamentals/edgar_client.py` + `src/fundamentals/ttm.py` |

No paid vendor is used anywhere in this pipeline. Every scalar in
`metrics.csv` carries its us-gaap/dei tag(s), accession number(s), and
period end, so any number is traceable to the exact filing that produced
it — see `output/dq/<TICKER>.md` for the per-name data-quality report and
`output/*_config_snapshot.yaml` for the exact config each run used.

## Methodology

- `methodology.md` — the mechanical *how* for every stage: universe
  exclusion rules (SIC map, ADR/FPI and ETF/fund detection), TTM stitching
  (quarter tiling, restatement/duplicate handling, fiscal-year-change
  tolerance), every metric's formula and stated assumption, and the screen
  stage's gates/funnel/composite/sensitivity logic.
- `config/thresholds.yaml` — every dial's value, with its rationale
  written inline as a comment. The "why" behind each threshold lives next
  to the value itself, not in a separate document.
- Division of labor: this codebase scaffolds, tests, and computes
  mechanically. It does not choose thresholds, decide which survivors are
  "real," write a thesis, or rank finalists by judgment — that's left to
  whoever runs it, and every dial lives in one config file so that
  judgment is easy to see and change.

## How to reproduce

Requires Python 3.11 or newer (3.12 and 3.13 also work).

```bash
python3 -m venv .venv          # or python3.11 / python3.12 explicitly
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: set EDGAR_USER_AGENT="Your Name your.email@example.com"
```

**No other keys are required.** `.env` needs only `EDGAR_USER_AGENT` — SEC
requires every requester to declare one (see
https://www.sec.gov/os/webmaster-faq#developers); the client refuses to
run without it (fail loud, not silent). The rest of the pipeline runs on
SEC's own public endpoints plus yfinance/Stooq, neither of which needs an
account.

Run the stages in order (each reads the previous stage's frozen output; no
step re-fetches unless told to). A full first run takes a while — the
universe is rebuilt from scratch and the client self-throttles to 8
requests/second to stay inside SEC's fair-access limits. To confirm your
setup works before committing to that, run the metrics stage against a
handful of names first: `python3 -m src.metrics.build --live --limit 25`.

```bash
python3 -m src.universe.build               # SEC universe -> universe.csv (needs network)
python3 -m src.metrics.build --live         # fetch + stitch fundamentals (needs network; see note below)
python3 -m src.screen.run                   # gates + funnel + composite + sensitivity (offline)
python3 -m src.report.top10_summary         # top-N numbers table -> output/top10_numbers_<date>.xlsx (offline)
```

- `src.universe.build` — assembles the base list of SEC-listed common
  stock, applies exclusions (financials, REITs/BDCs, SPACs, ADR/FPIs,
  non-operating filers), and prices survivors to apply the configured cap
  band. Writes `data/processed/universe.csv`,
  `output/universe_funnel_summary.txt`, `output/universe_config_snapshot.yaml`.
- `src.metrics.build` — for every universe survivor, stitches TTM
  fundamentals with full provenance and computes every configured metric
  (including revenue growth). Writes `data/processed/metrics.csv`, one
  `output/dq/<TICKER>.md` per name, `output/metrics_run_summary.txt`.
  Useful flags: `--tickers FIZZ,SMPL`, `--limit N`, `--config <path>`.
- `src.screen.run` — applies the configured gates and composite score to
  the frozen `metrics.csv` (no network). Writes
  `data/processed/screen_results.csv`, `output/funnel_<date>.md`,
  `output/sensitivity_<date>.md`.
- `src.report.top10_summary` — the numbers-only deliverable: top N by
  `composite_rank`, nothing judged. Writes `output/top10_numbers_<date>.xlsx`.
  Flags: `--top-n N`, `--out-xlsx <path>`.

Optional reconciliation harness (prints computed TTM figures next to a
blank for hand-entry against the actual filing — never fills the value
itself; useful for spot-checking the pipeline against a few real names):

```bash
python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN,DEMO,CALM --live
```

**Important — `--live` on a first run.** `src.metrics.build` is cache-first
by design: it reads previously downloaded filings from `data/raw/` and will
*not* hit the network unless you pass `--live`. On a fresh clone that cache
is empty, so **your first `src.metrics.build` must include `--live`**:

```bash
python3 -m src.metrics.build --live
```

Without it the run completes "successfully" but resolves nothing (every
name reports `companyfacts unavailable (cache miss)`), and every later
stage yields zero survivors. Later runs can drop `--live` to re-use the
cache. Expect the first live run to take a while — the pipeline
self-throttles to 8 requests/second to respect SEC's fair-access limits.

**Runtime note:** the full pipeline has been verified end-to-end from a
fresh clone against live SEC/yfinance endpoints. The test suite itself runs
fully offline against synthetic fixtures, so `pytest` passing confirms
mechanics, not live data shapes — see `LIMITATIONS.md` for what that
distinction does and doesn't guarantee.

### Tests

```bash
python3 -m pytest -q
```

(Invoke via `python3 -m pytest` rather than a bare `pytest` — that
guarantees the tests run against the interpreter your virtualenv installed
the dependencies into, rather than whichever `pytest` happens to be first
on your `PATH`.)

Runs fully offline against synthetic fixtures (`tests/fixtures/`,
`tests/fixtures_ttm.py` — hand-built to match documented response shapes,
never recorded from live calls; see `tests/fixtures/README.md`). 296
tests, all green as of this writing.

### Integrity flags

A name can clear every gate and still be a mechanical artifact rather than
a cheap company. The pipeline detects the recognizable shapes of that
problem and records them per name in `screen_results.csv`
(`integrity_flags`, `integrity_notes`) and in the top-N spreadsheet:

| Flag | Meaning |
|---|---|
| `implausible_gm` | Gross margin outside ±100% — a revenue or cost input is wrong |
| `implausible_pe` | Positive P/E under 3x — usually a one-time gain or a bad stitch, not a bargain |
| `tax_benefit_earnings` | Net income exceeds pretax income, so earnings are tax-driven |
| `negative_equity` | Negative book equity; ROIC's denominator is unreliable |
| `dual_class_mcap` | Multiple listed share classes, so market cap depends on summing them correctly. **Under-reports** — see `LIMITATIONS.md` |
| `thin_revenue` | TTM revenue at or near zero — possibly a non-operating instrument |
| `pending_ma` | A merger proxy (DEFM14A/PREM14A) filed in the last 400 days; price may be pinned to a deal |
| `proxy_data_present` | Payload contained non-statement XBRL (filtered out, but worth verifying) |

**Flags never exclude a name** — they don't affect gate outcomes or rank.
Every check is a heuristic, and a heuristic that silently drops rows costs
real candidates invisibly. The pipeline surfaces; you decide.

Related fix: XBRL fact extraction is restricted to 10-K/10-Q filings and
their amendments. `companyfacts` aggregates every filing type an issuer
submits, and since the SEC's pay-versus-performance rule, proxy statements
carry us-gaap-tagged figures that are *not* financial-statement values —
one of which could otherwise be stitched into TTM net income and fabricate
an absurd P/E.

### Config

`config/thresholds.yaml` encodes the default thresholds, each with its
rationale written as an inline comment. Every pipeline run copies this
file next to its output so results stay traceable to the exact dials
used. Thresholds are never chosen or modified by automated tooling — edit
the file yourself to change what counts as a survivor.

## Limitations

See `LIMITATIONS.md` for the full list. Highlights:

- **Screens lie.** This is a point-in-time snapshot, not a backtest, with
  no performance track record and no investment advice implied anywhere.
- **A meaningful share of survivors may be "rescue tier"** (market cap
  recovered from `dei` cover-page shares rather than the primary XBRL
  frames endpoint) — disclosed per-row, not hidden.
- **The cap-floor sensitivity sweep understates true sensitivity** to a
  lower floor, since names below the configured floor are never priced at
  all in a given run.
- **Known false positives are flagged, not silently dropped.** Tax-driven
  earnings, implausible ratios, dual-class market caps, non-operating
  instruments, and pending-merger names each raise an `integrity_flags`
  entry rather than being excluded — see [Integrity
  flags](#integrity-flags). A flag means "verify before trusting this
  multiple," and an *unflagged* name is not a verified name.
- **`revenue_growth_ttm_yoy` is quarter-tiling only** (no annual+ytd
  fallback) and will read undefined, not guessed, for recent IPOs or
  fiscal-year changes spanning the lookback window.

## License

MIT — see [LICENSE](LICENSE). Use it, fork it, change the thresholds, build
something else on top of it. No attribution obligation beyond keeping the
license notice.

## Disclaimer

Nothing in this repository is investment advice. It is a mechanical
screening tool built from public SEC filings and free market-data sources,
run at a single point in time. No output here — gate pass/fail, composite
rank, or a top-N numbers table — constitutes a recommendation to buy,
sell, or hold any security. Past screening results are not indicative of
future performance; this is not a backtest and carries no performance
claim. Verify every figure against the underlying filing before relying on
it for anything beyond a research starting point.
