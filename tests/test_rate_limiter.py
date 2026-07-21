from src.fundamentals.rate_limiter import RateLimiter


class FakeClock:
    """Deterministic clock so timing tests don't depend on real wall-clock
    sleeps (fast, and not flaky under CI load)."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_first_call_never_waits():
    clock = FakeClock()
    limiter = RateLimiter(8.0, time_func=clock.time, sleep_func=clock.sleep)
    limiter.wait()
    assert clock.sleeps == []


def test_second_call_immediately_after_waits_min_interval():
    clock = FakeClock()
    limiter = RateLimiter(8.0, time_func=clock.time, sleep_func=clock.sleep)
    limiter.wait()
    limiter.wait()  # called at t=0 again (no time elapsed) -> must wait 1/8s
    assert len(clock.sleeps) == 1
    assert clock.sleeps[0] == 1.0 / 8.0


def test_no_wait_if_enough_time_already_elapsed():
    clock = FakeClock()
    limiter = RateLimiter(8.0, time_func=clock.time, sleep_func=clock.sleep)
    limiter.wait()
    clock.now += 1.0  # plenty of time has passed
    limiter.wait()
    assert clock.sleeps == []


def test_partial_elapsed_time_waits_the_remainder():
    clock = FakeClock()
    limiter = RateLimiter(8.0, time_func=clock.time, sleep_func=clock.sleep)
    limiter.wait()
    clock.now += 0.05  # less than 1/8 = 0.125s has passed
    limiter.wait()
    assert len(clock.sleeps) == 1
    assert abs(clock.sleeps[0] - (0.125 - 0.05)) < 1e-9


def test_rejects_non_positive_rate():
    import pytest

    with pytest.raises(ValueError):
        RateLimiter(0)
    with pytest.raises(ValueError):
        RateLimiter(-1)


def test_eight_calls_take_at_least_seven_intervals():
    clock = FakeClock()
    limiter = RateLimiter(8.0, time_func=clock.time, sleep_func=clock.sleep)
    for _ in range(8):
        limiter.wait()
    assert clock.now >= 7 * (1.0 / 8.0) - 1e-9
