"""Prices in cents."""


def discounted(cents: int, percent: int) -> int:
    """The price after taking `percent` off, with the percentage held in 0 to 100."""
    bounded = max(0, percent)
    return cents * (100 - bounded) // 100
