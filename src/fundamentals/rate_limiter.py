"""Token-bucket-free, simple fixed-interval rate limiter.

Rationale: SEC's fair-access guidance caps at 10 req/s; methodology.md WP-1
tightens that to <=8 req/s as a safety margin. A minimal sleep-until-next-slot
limiter is sufficient here (single-process, single-threaded client) — no need
for a full token-bucket implementation at this scope. Kept as its own class
so rate-limiter timing can be unit tested independently of any HTTP code
(per WP-1 test requirements) using an injectable clock/sleep function.
"""

from __future__ import annotations

import time
from typing import Callable


class RateLimiter:
    """Blocks callers so calls to `wait()` are spaced >= 1/max_per_second apart.

    `time_func` and `sleep_func` are injectable so tests can use a fake clock
    instead of real wall-clock sleeps (see tests/test_rate_limiter.py).
    """

    def __init__(
        self,
        max_per_second: float,
        time_func: Callable[[], float] = time.monotonic,
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_per_second <= 0:
            raise ValueError("max_per_second must be > 0")
        self._min_interval = 1.0 / max_per_second
        self._time = time_func
        self._sleep = sleep_func
        self._last_call: float | None = None

    def wait(self) -> None:
        """Block (if needed) so this call starts >= min_interval after the last."""
        now = self._time()
        if self._last_call is not None:
            elapsed = now - self._last_call
            remaining = self._min_interval - elapsed
            if remaining > 0:
                self._sleep(remaining)
                now = self._time()
        self._last_call = now
