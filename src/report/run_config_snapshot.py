"""Copy the active config next to a run's output, so every result is
traceable to the exact dials that produced it (config/thresholds.yaml
header comment, and methodology.md WP-1 pattern referenced there).

This is generic run-provenance plumbing, not a threshold/policy decision —
it copies whatever config file it's given verbatim. src/report/ was an
empty stub package after WP-1 (see methodology.md §2, "report/ # funnel
stats, ranked shortlist, tearsheet data"); WP-2 is the first work package
that needs this helper, so it lands here rather than being duplicated
per-WP.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path


def snapshot_config(config_path: Path | str, output_dir: Path | str, run_label: str) -> Path:
    """Copy config_path into output_dir as '<run_label>_config_snapshot.yaml'.

    Filename includes the run label (e.g. "universe") so multiple WPs'
    snapshots coexist in the same output/ directory without collisions.
    """
    config_path = Path(config_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    dest = output_dir / f"{run_label}_config_snapshot.yaml"
    shutil.copyfile(config_path, dest)
    return dest


def run_timestamp() -> str:
    """UTC ISO-8601 timestamp for stamping funnel summaries / as_of fields,
    consistent with WP-1's today_utc() choice of UTC over local time
    (src/fundamentals/cache.py) for cross-machine determinism."""
    return datetime.now(timezone.utc).isoformat()
