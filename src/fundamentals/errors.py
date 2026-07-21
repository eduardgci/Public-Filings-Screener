"""Structured error records for the EDGAR client.

Design rationale: methodology.md WP-1 requires the client to "fail loudly with
a structured error record — never silently skip an issuer." A raised
exception alone would satisfy "fail loudly" for a single call, but a batch
fetch (the 5-ticker demo, and later the full universe) needs to keep going
and report *which* issuers failed and why, without swallowing the failure.
FetchError is both raisable and carries structured fields so callers can
collect a list of failures for a data-quality report (WP-1 scope: raise/
collect; WP-1 does NOT decide what a screening run does with those records).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class FetchError(Exception):
    """A structured, non-silent record of a failed fetch for one issuer/URL.

    Subclasses Exception so it can be `raise`d directly for single-fetch
    callers, while still being a plain dataclass that batch callers can
    catch, collect into a list, and serialize (e.g. to the data-quality
    report in a later WP) without re-parsing an exception message.
    """

    url: str
    reason: str
    cik: str | None = None
    ticker: str | None = None
    status_code: int | None = None
    attempts: int = 1
    occurred_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def __post_init__(self) -> None:
        # Exception.__init__ sets args/str() so tracebacks and str(err) are
        # readable even if a caller only logs the exception, not the fields.
        Exception.__init__(self, self.to_message())

    def to_message(self) -> str:
        who = self.ticker or self.cik or "unknown-issuer"
        status = f" status={self.status_code}" if self.status_code else ""
        return (
            f"EDGAR fetch failed for {who}: {self.reason}{status} "
            f"(url={self.url}, attempts={self.attempts})"
        )

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "reason": self.reason,
            "cik": self.cik,
            "ticker": self.ticker,
            "status_code": self.status_code,
            "attempts": self.attempts,
            "occurred_at": self.occurred_at,
        }


class ConfigError(Exception):
    """Raised for missing/invalid client configuration (e.g. no User-Agent).

    Deliberately distinct from FetchError: this is a setup problem, not a
    per-issuer fetch failure, and should abort the whole run rather than be
    collected into a per-issuer error list.
    """
