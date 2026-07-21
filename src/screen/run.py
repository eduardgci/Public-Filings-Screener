"""WP-5 CLI: gates, funnel, composite, sensitivity over the frozen
data/processed/metrics.csv.

    python3 -m src.screen.run

Reads ONLY frozen/cached data (data/processed/metrics.csv, universe.csv, the
frozen price store, and cached companyfacts JSON) -- no network access
anywhere in this module or anything it calls. Writes:

  data/processed/screen_results.csv   one row per metrics.csv row (1,112),
                                       every gate's pass/fail/not_applied +
                                       reason, composite score + rank for
                                       survivors.
  output/funnel_YYYY-MM-DD.md         per-stage funnel counts.
  output/sensitivity_YYYY-MM-DD.md    threshold sensitivity sweeps.
  output/screen_config_snapshot.yaml  copy of the exact config used.
  output/screen_run_summary.txt       run summary (also printed).

DIVISION OF LABOR: this script applies gates and ranks mechanically. It does
not choose thresholds, judge a company, or rank finalists by opinion.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date
from pathlib import Path

from src.config import load_thresholds
from src.report.run_config_snapshot import snapshot_config
from src.screen.composite import COMPONENTS, compute_composite
from src.screen.data import build_screen_inputs, load_metrics_rows
from src.screen.funnel import compute_funnel, render_funnel_markdown
from src.screen.gates import GATE_ORDER, evaluate_gates
from src.screen.integrity import evaluate as evaluate_integrity
from src.screen.sensitivity import render_sensitivity_markdown, run_sensitivity


def _gate_status_str(passed) -> str:
    if passed is True:
        return "pass"
    if passed is False:
        return "fail"
    return "not_applied"


def build_results_rows(screen_inputs, thresholds) -> tuple[list[dict], list, list]:
    outcomes = []
    composite_survivors = []
    result_rows = []

    for si in screen_inputs:
        oc = evaluate_gates(si, thresholds)
        outcomes.append(oc)
        if oc.survives_all_applied_gates:
            composite_survivors.append(si)

    ranked = compute_composite(composite_survivors)
    rank_by_ticker = {r.ticker: r for r in ranked}

    for si, oc in zip(screen_inputs, outcomes):
        row = {
            "ticker": si.ticker, "cik": si.cik, "tier": si.tier,
            "core_ok": si.core_ok, "core_missing": "|".join(si.core_missing),
            "load_note": si.load_note or "",
        }
        for gname in GATE_ORDER:
            g = oc.gates.get(gname)
            row[f"gate_{gname}"] = _gate_status_str(g.passed) if g else ""
            row[f"gate_{gname}_reason"] = g.reason if g else ""
            row[f"gate_{gname}_value"] = "" if (g is None or g.value is None) else repr(g.value)
        row["net_debt_ebitda_value"] = "" if oc.net_debt_ebitda_value is None else repr(oc.net_debt_ebitda_value)
        row["interest_coverage_value"] = "" if oc.interest_coverage_value is None else repr(oc.interest_coverage_value)
        row["survives_all_applied_gates"] = oc.survives_all_applied_gates
        row["failing_gates"] = "|".join(oc.failing_gates)

        # Integrity flags never change gate outcome or rank — they are
        # advisory columns telling the reader what to verify. See
        # src/screen/integrity.py for why this is flag-not-exclude.
        row.update(evaluate_integrity(
            metric_set=si.metric_set,
            bundle=si.bundle,
            universe_row=si.universe_row,
            sibling_tickers=si.sibling_tickers,
            recent_forms=si.recent_forms,
            recent_filing_dates=si.recent_filing_dates,
            non_statement_forms=si.non_statement_forms,
        ).as_columns())

        cr = rank_by_ticker.get(si.ticker)
        if cr is not None:
            row["composite_score"] = "" if cr.score is None else repr(cr.score)
            row["composite_rank"] = "" if cr.rank is None else cr.rank
            row["n_components_available"] = cr.n_components_available
            for comp in COMPONENTS:
                cv = cr.components.get(comp)
                rk = cr.component_ranks.get(comp)
                row[f"component_{comp}_raw"] = "" if (cv is None or cv.raw is None) else repr(cv.raw)
                row[f"component_{comp}_rank"] = "" if rk is None else repr(rk)
        else:
            row["composite_score"] = ""
            row["composite_rank"] = ""
            row["n_components_available"] = ""
            for comp in COMPONENTS:
                row[f"component_{comp}_raw"] = ""
                row[f"component_{comp}_rank"] = ""

        result_rows.append(row)

    return result_rows, outcomes, ranked


def csv_fieldnames() -> list[str]:
    base = ["ticker", "cik", "tier", "core_ok", "core_missing", "load_note"]
    for gname in GATE_ORDER:
        base += [f"gate_{gname}", f"gate_{gname}_reason", f"gate_{gname}_value"]
    base += ["net_debt_ebitda_value", "interest_coverage_value",
            "survives_all_applied_gates", "failing_gates",
            "integrity_flags", "integrity_notes",
            "composite_score", "composite_rank", "n_components_available"]
    for comp in COMPONENTS:
        base += [f"component_{comp}_raw", f"component_{comp}_rank"]
    return base


def main(argv=None):
    ap = argparse.ArgumentParser(description="WP-5: gates + funnel + composite + sensitivity.")
    ap.add_argument("--metrics-csv", default="data/processed/metrics.csv")
    ap.add_argument("--universe", default="data/processed/universe.csv")
    ap.add_argument("--cache-dir", default="data/raw")
    ap.add_argument("--out-csv", default="data/processed/screen_results.csv")
    ap.add_argument("--output-dir", default="output")
    ap.add_argument("--config", default=None, help="path to thresholds.yaml (default: repo config)")
    ap.add_argument("--skip-sensitivity", action="store_true",
                    help="skip the sensitivity sweep (faster iteration; DoD run must include it)")
    args = ap.parse_args(argv)

    thresholds = load_thresholds(args.config)
    metrics_rows = load_metrics_rows(args.metrics_csv)
    screen_inputs = build_screen_inputs(metrics_rows, thresholds,
                                        universe_path=args.universe, cache_dir=args.cache_dir)

    result_rows, outcomes, ranked = build_results_rows(screen_inputs, thresholds)

    Path(args.out_csv).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_fieldnames())
        w.writeheader()
        for row in result_rows:
            w.writerow({k: row.get(k, "") for k in csv_fieldnames()})

    stats = compute_funnel(outcomes)
    today = date.today().isoformat()
    funnel_path = Path(args.output_dir) / f"funnel_{today}.md"
    funnel_path.parent.mkdir(parents=True, exist_ok=True)
    funnel_path.write_text(render_funnel_markdown(stats), encoding="utf-8")

    if not args.skip_sensitivity:
        sens = run_sensitivity(screen_inputs, thresholds)
        sens_path = Path(args.output_dir) / f"sensitivity_{today}.md"
        sens_path.write_text(render_sensitivity_markdown(sens), encoding="utf-8")
    else:
        sens_path = None

    config_path = args.config or "config/thresholds.yaml"
    snapshot_config(config_path, args.output_dir, "screen")

    summary_lines = [
        "Screen run summary (WP-5)",
        f"generated: {today}",
        f"metrics.csv rows processed: {stats.universe_total}",
        f"core-resolved: {stats.core_resolved}",
        f"core-missing: {stats.core_missing}",
        "",
        "Gate pass/fail/not_applied counts:",
    ]
    for gname in GATE_ORDER:
        summary_lines.append(f"  {gname}: pass={stats.stage_pass[gname]} "
                             f"fail={stats.stage_fail[gname]} not_applied={stats.stage_not_applied[gname]}")
    summary_lines += [
        "",
        f"SURVIVORS (pass every applied gate): {stats.survivors}",
        f"survivors ranked by composite score: {sum(1 for r in ranked if r.rank is not None)}",
        "",
        f"wrote {args.out_csv} ({len(result_rows)} rows)",
        f"wrote {funnel_path}",
    ]
    if sens_path:
        summary_lines.append(f"wrote {sens_path}")
    summary_lines.append("")
    summary_lines.append("Division of labor: this run applied gates and ranked survivors")
    summary_lines.append("mechanically from config/thresholds.yaml. No threshold was chosen,")
    summary_lines.append("no company was judged, and no finalist was ranked by opinion here.")

    summary_path = Path(args.output_dir) / "screen_run_summary.txt"
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    print("\n".join(summary_lines))


if __name__ == "__main__":
    main()
