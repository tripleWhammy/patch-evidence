"""Retry backoff."""


def delay_seconds(attempt: int) -> int:
    """The wait before retry number `attempt`, counted from 1, capped at one minute."""
    exponent = min(max(attempt, 1), 10) - 1
    return min(2**exponent, 60)
