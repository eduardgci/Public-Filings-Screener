"""Resume-support tests for src/metrics/build.py."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from src.metrics.build import _summarize, main


def _universe(tmp_path, tickers):
    p = tmp_path / "universe.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ticker", "cik", "name", "market_cap",
                                          "excluded", "exclusion_reason",
                                          "is_multi_class_shares"])
        w.writeheader()
        for i, t in enumerate(tickers):
            w.writerow({"ticker": t, "cik": f"{i+1:010d}", "name": f"{t} Inc",
                        "market_cap": "200000000", "excluded": "False",
                        "exclusion_reason": "", "is_multi_class_shares": "False"})
    return p


def _run(tmp_path, universe, extra=()):
    out = tmp_path / "metrics.csv"
    main([
        "--universe", str(universe), "--out-csv", str(out),
        "--cache-dir", str(tmp_path / "raw"), "--dq-dir", str(tmp_path / "dq"),
        "--summary", str(tmp_path / "summary.txt"), *extra,
    ])
    return out


def _tickers_in(path):
    with open(path, newline="", encoding="utf-8") as f:
        return [r["ticker"] for r in csv.DictReader(f)]


def test_rows_are_written_even_with_no_cached_data(tmp_path):
    """Every name still produces a row (with a reason), so an interrupted
    run leaves a readable file rather than nothing."""
    u = _universe(tmp_path, ["AAA", "BBB", "CCC"])
    out = _run(tmp_path, u)
    assert _tickers_in(out) == ["AAA", "BBB", "CCC"]


def test_resume_skips_names_already_present(tmp_path):
    u = _universe(tmp_path, ["AAA", "BBB", "CCC"])
    out = _run(tmp_path, u)

    # simulate an interrupted run: truncate to the first name only
    with open(out, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys())
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerow(rows[0])
    assert _tickers_in(out) == ["AAA"]

    _run(tmp_path, u, extra=["--resume"])
    assert _tickers_in(out) == ["AAA", "BBB", "CCC"], "resume must append, not restart"


def test_resume_does_not_duplicate_rows_when_already_complete(tmp_path):
    u = _universe(tmp_path, ["AAA", "BBB"])
    out = _run(tmp_path, u)
    _run(tmp_path, u, extra=["--resume"])
    assert _tickers_in(out) == ["AAA", "BBB"]


def test_resume_with_no_existing_file_starts_fresh(tmp_path):
    u = _universe(tmp_path, ["AAA", "BBB"])
    out = _run(tmp_path, u, extra=["--resume"])
    assert _tickers_in(out) == ["AAA", "BBB"]


def test_without_resume_the_file_is_overwritten(tmp_path):
    u = _universe(tmp_path, ["AAA", "BBB"])
    out = _run(tmp_path, u)
    _run(tmp_path, u)
    assert _tickers_in(out) == ["AAA", "BBB"], "a plain re-run must not append"


def test_summary_counts_cover_the_whole_file_after_resume(tmp_path):
    """The bug a naive resume would introduce: totals reflecting only the
    resumed portion."""
    u = _universe(tmp_path, ["AAA", "BBB", "CCC"])
    out = _run(tmp_path, u)
    with open(out, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys())
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerow(rows[0])

    _run(tmp_path, u, extra=["--resume"])
    assert (tmp_path / "summary.txt").read_text().count("processed: 3") == 1


def test_summarize_handles_both_string_and_native_booleans():
    assert _summarize([{"core_ok": "True", "tier": "evaluated"}])["core_ok"] == 1
    assert _summarize([{"core_ok": True, "tier": "evaluated"}])["core_ok"] == 1
    assert _summarize([{"core_ok": False, "tier": "evaluated"}])["core_missing"] == 1


def test_summarize_distinguishes_admitted_from_rejected_rescues():
    rows = [
        {"tier": "rescue", "rescue_status": "rescued: dei shares x price = 1 within D1 band",
         "core_ok": "True"},
        {"tier": "rescue", "rescue_status": "rescue failed: no price", "core_ok": "True"},
        {"tier": "rescue", "rescue_status": "rescue computed mcap 9 outside D1 band "
                                            "[1, 2] — not admitted (universe rule)", "core_ok": "True"},
    ]
    s = _summarize(rows)
    assert s["rescue_admitted"] == 1
    assert s["rescue_not_admitted"] == 2


def test_summarize_counts_missing_companyfacts_separately():
    rows = [{"reason": "companyfacts not available (no XBRL facts filed)",
             "tier": "evaluated", "core_ok": "False"}]
    s = _summarize(rows)
    assert s["no_companyfacts"] == 1
    assert s["core_ok"] == 0 and s["core_missing"] == 0, "unavailable is neither"
