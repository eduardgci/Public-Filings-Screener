"""Config + .env loading. No thresholds are decided here — this only reads
config/thresholds.yaml verbatim and exposes the EDGAR User-Agent from .env.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
THRESHOLDS_PATH = REPO_ROOT / "config" / "thresholds.yaml"


def load_thresholds(path: Path | str | None = None) -> dict:
    path = Path(path) if path else THRESHOLDS_PATH
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_edgar_user_agent(env_path: Path | str | None = None) -> str | None:
    """Read EDGAR_USER_AGENT from .env (or process env if already set).

    Returns None (not a default) if unset — the client's own ConfigError
    guard is the single place that decides that's fatal, so this loader
    stays a dumb pass-through and doesn't duplicate that policy.
    """
    load_dotenv(dotenv_path=env_path or (REPO_ROOT / ".env"))
    return os.environ.get("EDGAR_USER_AGENT")
