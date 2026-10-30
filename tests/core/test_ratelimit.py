"""Phase 8: per-user rate limit (sliding one-minute window)."""

import pytest

from backend.core.ratelimit import RateLimitedError, RateLimiter


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_allows_up_to_the_limit_then_refuses():
    clock = Clock()
    limiter = RateLimiter(3, clock=clock)
    for _ in range(3):
        limiter.check("rahul")
    with pytest.raises(RateLimitedError, match="3 calls per minute") as e:
        limiter.check("rahul")
    assert 1 <= e.value.retry_after <= 61


def test_limits_are_per_user():
    limiter = RateLimiter(1, clock=Clock())
    limiter.check("rahul")
    limiter.check("priya")                    # someone else is not affected
    with pytest.raises(RateLimitedError):
        limiter.check("rahul")


def test_window_slides():
    clock = Clock()
    limiter = RateLimiter(2, clock=clock)
    limiter.check("a")
    clock.now += 30
    limiter.check("a")
    clock.now += 31                            # the first call is now older than 60s
    limiter.check("a")
    with pytest.raises(RateLimitedError):
        limiter.check("a")


def test_zero_disables():
    limiter = RateLimiter(0, clock=Clock())
    for _ in range(1000):
        limiter.check("a")
