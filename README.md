# Public Filings Screener

[![tests](https://github.com/eduardgci/Public-Filings-Screener/actions/workflows/tests.yml/badge.svg)](https://github.com/eduardgci/Public-Filings-Screener/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/eduardgci/Public-Filings-Screener/blob/master/run_in_colab.ipynb)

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

## How to run it

**Never used a terminal before? This section assumes nothing.** Follow it
top to bottom and you'll get a spreadsheet of results. If you're already
comfortable with Python, skip to the [Command reference](#command-reference).

### Zero-install option: run it in Google Colab

Nothing to install. Click the badge —
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/eduardgci/Public-Filings-Screener/blob/master/run_in_colab.ipynb)
— it opens a notebook that clones the repo, installs the pinned
dependencies, sets your `EDGAR_USER_AGENT`, and runs all four stages from a
single **Runtime → Run all**, then shows the ranked top-N table. Enter a
real name and email in the form (SEC requires it on every request; no key,
no account), and start with the `quick_smoke_test` mode to confirm the live
pull works before attempting a `full_run`.

### What you'll need

- A Mac or Windows PC
- An internet connection
- About 20 minutes of setup, then a couple of hours where the computer
  works on its own and you can walk away
- **No accounts, no API keys, no payment.** Everything this uses is free
  and public.

### Step 1 — Install Python (one time)

Python is the language this tool is written in. Your computer probably
doesn't have the right version yet.

Go to **[python.org/downloads](https://www.python.org/downloads/)** and
click the big yellow download button. Open the file it downloads and click
through the installer.

> **Windows users:** on the first installer screen, tick the box that says
> **"Add python.exe to PATH"** before clicking Install. It's easy to miss
> and things won't work without it.

### Step 2 — Download this project

At the top of this page, click the green **Code** button, then **Download
ZIP**. Once it downloads, double-click the ZIP to unpack it, and drag the
resulting folder somewhere you'll find it again — your Desktop is fine.

### Step 3 — Open a terminal in that folder

A terminal is a window where you type commands instead of clicking.

**On a Mac:** open the Terminal app (press `Cmd + Space`, type "Terminal",
press Enter). Type `cd ` — that's c, d, and a space — then drag the project
folder from Finder onto the Terminal window. It'll fill in the path. Press
Enter.

**On Windows:** open the project folder in File Explorer, click once in the
address bar at the top (the part showing the folder path), type
`powershell`, and press Enter.

You should now see a window with the project folder's name in it. Every
command below gets typed here, one at a time, pressing Enter after each.

### Step 4 — Install what the tool needs (one time)

Copy and paste these one at a time.

**Mac:**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Windows:**

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

The last one prints a lot of text for a minute. That's normal.

After the second command, your prompt should show `(.venv)` at the start of
the line. That means you're set up correctly. **You'll need to run that
activate line every time you open a new terminal window** — it's the single
most common thing people forget.

### Step 5 — Tell the SEC who you are (one time)

The SEC requires anyone downloading their data to identify themselves. It's
not an account or a signup — just a name and email sent along with each
request, so they can contact you if your program misbehaves.

Run this, with your own name and email in place of the example:

**Mac:**

```bash
echo 'EDGAR_USER_AGENT="Jane Doe jane@example.com"' > .env
```

**Windows:**

```powershell
'EDGAR_USER_AGENT="Jane Doe jane@example.com"' | Out-File -Encoding utf8 .env
```

That's the only configuration this tool needs.

### Step 6 — Run the screener

Four commands, in this order. Each one has to finish before you start the
next.

```bash
python3 -m src.universe.build
python3 -m src.metrics.build --live
python3 -m src.screen.run
python3 -m src.report.top10_summary
```

> **Windows users:** type `python` instead of `python3` in every command.

What each one does, in plain terms:

| Command | What it's doing | How long |
|---|---|---|
| `universe.build` | Gets the list of every company on US exchanges, throws out banks, REITs, shell companies and foreign filers, then keeps the ones in your target size range | 30–60 min |
| `metrics.build --live` | Downloads each surviving company's actual SEC filings and calculates its financials | 1–2 hours |
| `screen.run` | Applies the quality and value filters, ranks whatever survives | under a minute |
| `top10_summary` | Writes your results to a spreadsheet | seconds |

The first two are slow because the tool deliberately limits itself to 8
requests per second to stay within the SEC's fair-use rules. It'll print
progress as it goes. You can leave it running and do something else — just
don't close the terminal window.

**Want to check your setup before committing to the long version?** Run
`python3 -m src.metrics.build --live --limit 25` first. It does the same
thing for only 25 companies and finishes in a couple of minutes. If that
works, the full run will too.

### Step 7 — Look at your results

Open the `output` folder inside the project. You'll find:

- **`top10_numbers_<date>.xlsx`** — the main thing. Open it in Excel or
  Numbers. Ten companies, ranked, with their key figures.
- `funnel_<date>.md` — how many companies got eliminated at each step
- `dq/` — one file per company explaining any figure that couldn't be
  calculated cleanly

In the spreadsheet, pay attention to the **"Integrity flags"** column. A
flag means the pipeline noticed something odd about that company's numbers
and you should check the actual filing before believing the figure. See
[Integrity flags](#integrity-flags) for what each one means.

**Then read the [Limitations](#limitations) section.** Clearing every filter
does not make a company a good investment — it means its published numbers
passed some arithmetic tests. The list is a starting point for research,
nothing more.

### Running it again later

Data goes stale — prices change daily, filings land quarterly. To refresh,
open a terminal in the project folder and run:

```bash
source .venv/bin/activate     # Windows: .venv\Scripts\activate
python3 -m src.universe.build
python3 -m src.metrics.build --live
python3 -m src.screen.run
python3 -m src.report.top10_summary
```

Monthly is a reasonable rhythm.

### If something goes wrong

| What you see | What it means |
|---|---|
| `command not found: python3` | Python isn't installed, or on Windows you missed the "Add to PATH" checkbox. Reinstall from Step 1. |
| `No module named 'openpyxl'` (or any module) | You forgot to activate. Run the activate line from Step 4 and try again. |
| `No module named 'src'` | You're in the wrong folder. Your terminal needs to be in the project folder itself — the one containing `README.md`. |
| Everything runs but you get **0 survivors** | You most likely left `--live` off the `metrics.build` command. It won't download anything without it. |
| `EDGAR_USER_AGENT` error | Step 5 didn't take. Re-run it, and check the quote marks copied over correctly. |
| It seems frozen | It probably isn't. The first two steps take hours and can go quiet for stretches. Leave it. |
| The run got interrupted (closed laptop, lost wifi, Ctrl-C) | You don't have to start over. Re-run the same command with `--resume` added: `python3 -m src.metrics.build --live --resume`. It picks up from where it stopped. |

### Command reference

For anyone who'd rather skip the walkthrough. Requires Python 3.11+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
echo 'EDGAR_USER_AGENT="Your Name you@example.com"' > .env

python3 -m src.universe.build               # SEC universe -> universe.csv (network)
python3 -m src.metrics.build --live         # fetch + stitch fundamentals (network)
python3 -m src.screen.run                   # gates + composite + sensitivity (offline)
python3 -m src.report.top10_summary         # top-N xlsx (offline)
```

- `src.universe.build` — base list of SEC-listed common stock, exclusions
  (financials, REITs/BDCs, SPACs, ADR/FPIs, non-operating filers), then
  prices survivors to apply the cap band. Writes
  `data/processed/universe.csv`, `output/universe_funnel_summary.txt`,
  `output/universe_config_snapshot.yaml`. Flags: `--config <path>`,
  `--limit N`.
- `src.metrics.build` — stitches TTM fundamentals with full provenance and
  computes every configured metric. Writes `data/processed/metrics.csv`,
  `output/dq/<TICKER>.md`, `output/metrics_run_summary.txt`. Flags:
  `--tickers FIZZ,SMPL`, `--limit N`, `--config <path>`, `--resume`.

  Rows are flushed to `metrics.csv` as they are computed, so an interrupted
  run leaves a usable partial file. `--resume` skips names already in that
  file and appends the rest — worth knowing for a multi-hour live run,
  particularly one that crosses midnight UTC (after which the fetch cache
  key rolls over and un-resumed work would re-download).
- `src.screen.run` — gates + composite over the frozen `metrics.csv`, no
  network. Writes `data/processed/screen_results.csv`,
  `output/funnel_<date>.md`, `output/sensitivity_<date>.md`.
- `src.report.top10_summary` — top N by `composite_rank`, nothing judged.
  Writes `output/top10_numbers_<date>.xlsx`. Flags: `--top-n N`,
  `--out-xlsx <path>`.

Only `EDGAR_USER_AGENT` is required — SEC mandates a declared User-Agent
(see https://www.sec.gov/os/webmaster-faq#developers) and the client
refuses to run without one. Everything else runs on SEC's public endpoints
plus yfinance/Stooq, neither of which needs an account.

**`--live` is required on a first run.** `src.metrics.build` is cache-first:
it reads previously downloaded filings from `data/raw/` and will not touch
the network without `--live`. On a fresh clone that cache is empty, so
without the flag the run "succeeds" while resolving nothing (every name
reports `companyfacts unavailable (cache miss)`) and every later stage
yields zero survivors. Later runs can drop it to reuse the cache.

Optional reconciliation harness — prints computed TTM figures beside a
blank for hand-entry against the actual filing, never filling the value
itself:

```bash
python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN,DEMO,CALM --live
```

**Runtime note:** the full pipeline has been verified end-to-end from a
fresh clone against live SEC/yfinance endpoints. The test suite itself runs
fully offline against synthetic fixtures, so `pytest` passing confirms
mechanics, not live data shapes — see `LIMITATIONS.md` for what that
distinction does and doesn't guarantee.

### Tests

*Optional — you don't need this to run the screener.* It's here so you can
confirm the code works correctly on your machine before trusting its
output.

```bash
python3 -m pytest -q
```

(Invoke via `python3 -m pytest` rather than a bare `pytest` — that
guarantees the tests run against the interpreter your virtualenv installed
the dependencies into, rather than whichever `pytest` happens to be first
on your `PATH`.)

Runs fully offline against synthetic fixtures (`tests/fixtures/`,
`tests/fixtures_ttm.py` — hand-built to match documented response shapes,
never recorded from live calls; see `tests/fixtures/README.md`). 360
tests; the badge at the top of this page shows whether they currently pass
on Python 3.11, 3.12 and 3.13.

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
| `dual_class_mcap` | The issuer has more than one listed share class (e.g. GOOG/GOOGL), so market cap — and every multiple built on it — depends on combining them correctly |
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

### Changing what gets screened

Everything the screener decides is controlled by one file:
**`config/thresholds.yaml`**. You can open it in any text editor — it's
plain text with the reasoning for each setting written next to it.

**You do not need to touch any code.** Change a number in that file, re-run
the last two commands, and you get a different screen.

After editing, you only need:

```bash
python3 -m src.screen.run
python3 -m src.report.top10_summary
```

Those two are fast and work offline, because they re-use the filings you
already downloaded. You only need to re-run the slow steps when you want
*fresher data*, not when you want *different filters*.

#### Common changes

**Screen bigger companies.** The default looks at $100M–$500M. For mid-caps
($2B–$10B), find the `market_cap` block and change:

```yaml
market_cap:
  floor_usd: 2.0e+9      # $2 billion
  ceiling_usd: 1.0e+10   # $10 billion
```

`1.0e+9` means one billion. Keep the `e+` format — it's how the file
expresses large numbers, and removing it will break the run. *(This is the
one change that also needs the slow steps re-run, since company size
determines who's in the universe at all.)*

**Accept lower margins.** The default only keeps companies with gross
margins above 25%, which rules out most retailers and distributors. To
allow 15%:

```yaml
gross_margin:
  min: 0.15    # 0.15 = 15%
```

**Allow more expensive companies.** The default rejects anything over 25x
earnings. To raise that to 40x:

```yaml
valuation:
  pe_max: 40
```

**Require less cash-flow history.** The default wants positive free cash
flow in the majority of the last 3 years. To only check the last year, set
`lookback_years: 1`. To be stricter, set it to `5`.

**Get more than 10 results.** That's not in the config — it's a flag on the
last command:

```bash
python3 -m src.report.top10_summary --top-n 25
```

#### A word of caution

These filters aren't neutral. Loosening one doesn't reveal hidden
opportunities — it changes what you're asking for, and the answer changes
accordingly.

The specific trap: if you keep adjusting settings until the results look
appealing, you've stopped screening and started fitting the filter to a
conclusion. The tool can't tell the difference, so nothing will warn you.

Every run copies your config next to its output
(`output/*_config_snapshot.yaml`), so you can always see exactly which
settings produced which list. Decide what you want the filters to mean
*before* you look at who passes.

### Config reference

`config/thresholds.yaml` holds every dial, each with its rationale as an
inline comment. Every pipeline run copies the file next to its output so
results stay traceable to the exact dials used. Thresholds are never chosen
or modified by automated tooling — edit the file yourself to change what
counts as a survivor.

To keep several setups side by side, copy the file and pass it to **every**
stage — all four accept `--config`:

```bash
cp config/thresholds.yaml config/midcap.yaml
# edit config/midcap.yaml

python3 -m src.universe.build  --config config/midcap.yaml
python3 -m src.metrics.build   --config config/midcap.yaml --live
python3 -m src.screen.run      --config config/midcap.yaml
python3 -m src.report.top10_summary
```

Passing it to only some stages would build the universe from one set of
dials and screen it with another — a result that looks coherent but isn't.
Each stage writes its own `output/*_config_snapshot.yaml` so you can check
afterwards which dials each one actually used.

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
