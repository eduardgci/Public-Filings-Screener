"""Phase-3 top-10 numbers table (methodology.md §3, REVISED 2026-07-20).

    python3 -m src.report.top10_summary

Reads ONLY frozen/cached output (data/processed/screen_results.csv,
data/processed/metrics.csv, data/processed/universe.csv) -- no network
access, no re-computation of anything. Writes one xlsx: the top N survivors
by composite_rank (default 10), one row each, with the numbers a reviewer
needs to decide who's worth a closer look -- revenue growth (TTM YoY and
latest-FY YoY), gross margin, the valuation multiples, FCF yield, ROIC, and
leverage. Every figure is copied straight from the already-computed,
already-tested metrics/screen tables; nothing here is normalized, judged,
labeled opportunity/trap, or given a bear case.

DIVISION OF LABOR: this is the last mechanical step of the screener (Phase 3).
It does not choose who's in the top N (that's `composite_rank`, already fixed
by WP-5's config-driven scoring), and it does not comment on any name. Whether
to look closer at any row is Phase 4, on request, per name (methodology.md
§3-4, revised 2026-07-20) -- never automatic.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date
from pathlib import Path
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

# (column header, metrics.csv column, number format) -- pulled verbatim from
# metrics.csv; order here is the order they appear in the sheet.
METRIC_COLUMNS = [
    ("Rev Growth TTM YoY", "revenue_growth_ttm_yoy", "0.0%"),
    ("Rev Growth Latest FY YoY", "revenue_growth_fy_yoy", "0.0%"),
    ("Gross Margin (TTM)", "gross_margin_ttm", "0.0%"),
    ("Trailing P/E (mkt-cap basis)", "trailing_pe_mcap", '0.0"x"'),
    ("EV/EBIT", "ev_ebit", '0.0"x"'),
    ("EV/FCF", "ev_fcf", '0.0"x"'),
    ("FCF Yield", "fcf_yield", "0.0%"),
    ("ROIC", "roic", "0.0%"),
    ("Net Debt/EBITDA", "net_debt_ebitda", '0.0"x"'),
]


def _read_csv(path: Path | str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _parse_value(raw: str) -> Optional[float]:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def build_rows(screen_results_path: Path | str, metrics_path: Path | str,
               universe_path: Path | str, top_n: int = 10) -> list[dict]:
    """Top `top_n` survivors by composite_rank, joined against metrics.csv
    (metric values + undefined-reason notes) and universe.csv (company name).
    Returns rows sorted by rank ascending; a name missing composite_rank
    entirely (didn't survive every applied gate) can never appear here."""
    screen_rows = _read_csv(screen_results_path)
    ranked = [r for r in screen_rows if str(r.get("composite_rank", "")).strip() != ""]
    ranked.sort(key=lambda r: int(r["composite_rank"]))
    ranked = ranked[:top_n]

    metrics_by_ticker = {r["ticker"]: r for r in _read_csv(metrics_path)}
    name_by_ticker = {r["ticker"]: r.get("name", "") for r in _read_csv(universe_path)}

    out = []
    for sr in ranked:
        ticker = sr["ticker"]
        mrow = metrics_by_ticker.get(ticker, {})
        row = {
            "rank": int(sr["composite_rank"]),
            "ticker": ticker,
            "company": name_by_ticker.get(ticker, ""),
            "composite_score": _parse_value(sr.get("composite_score", "")),
        }
        undefined_notes = []
        for header, col, _fmt in METRIC_COLUMNS:
            val = _parse_value(mrow.get(col, ""))
            row[col] = val
            if val is None:
                note = mrow.get(f"{col}__note", "").strip()
                if note:
                    undefined_notes.append(f"{header}: {note}")
        row["undefined_notes"] = "; ".join(undefined_notes)
        # Integrity flags ride along to the deliverable: a name can rank #1
        # and still be a mechanical artifact, and the top-N table is where
        # someone actually decides what to read next.
        row["integrity_flags"] = (sr.get("integrity_flags") or "").strip()
        out.append(row)
    return out


def write_xlsx(rows: list[dict], out_path: Path | str,
               source_note: str = "") -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Top 10"

    headers = (["Rank", "Ticker", "Company", "Composite Score"]
               + [h for h, _c, _f in METRIC_COLUMNS]
               + ["Integrity flags (verify before trusting)", "Notes (undefined figures only)"])
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="bottom")

    for row in rows:
        values = [row["rank"], row["ticker"], row["company"], row["composite_score"]]
        for _h, col, _fmt in METRIC_COLUMNS:
            values.append(row[col])
        values.append(row.get("integrity_flags", ""))
        values.append(row["undefined_notes"])
        ws.append(values)

    # number formats
    n = len(rows)
    ws.column_dimensions["D"].width = 14
    for r in range(2, n + 2):
        ws.cell(row=r, column=4).number_format = "0.000"
    for idx, (_h, _col, fmt) in enumerate(METRIC_COLUMNS):
        col_idx = 5 + idx  # A=1..D=4 fixed, metrics start at E=5
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = 16
        for r in range(2, n + 2):
            ws.cell(row=r, column=col_idx).number_format = fmt

    ws.column_dimensions["C"].width = 28
    flags_col = 5 + len(METRIC_COLUMNS)
    notes_col = flags_col + 1
    for col in (flags_col, notes_col):
        ws.column_dimensions[get_column_letter(col)].width = 40
        for r in range(2, n + 2):
            ws.cell(row=r, column=col).alignment = Alignment(wrap_text=True)

    ws.freeze_panes = "A2"

    if source_note:
        note_row = n + 3
        ws.cell(row=note_row, column=1, value=source_note).font = Font(italic=True, size=9)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Phase-3 top-10 numbers table (methodology.md §3).")
    ap.add_argument("--screen-results", default="data/processed/screen_results.csv")
    ap.add_argument("--metrics-csv", default="data/processed/metrics.csv")
    ap.add_argument("--universe", default="data/processed/universe.csv")
    ap.add_argument("--out-xlsx", default=None,
                    help="default: output/top10_numbers_<today>.xlsx")
    ap.add_argument("--top-n", type=int, default=10)
    args = ap.parse_args(argv)

    today = date.today().isoformat()
    out_xlsx = args.out_xlsx or f"output/top10_numbers_{today}.xlsx"

    rows = build_rows(args.screen_results, args.metrics_csv, args.universe, top_n=args.top_n)
    source_note = (
        f"Generated {today} from {args.screen_results}, {args.metrics_csv}, {args.universe} "
        f"(mechanical pull, no judgment applied -- methodology.md Phase 3, revised 2026-07-20)."
    )
    write_xlsx(rows, out_xlsx, source_note=source_note)
    print(f"wrote {out_xlsx} ({len(rows)} rows, top {args.top_n} by composite_rank)")


if __name__ == "__main__":
    main()
