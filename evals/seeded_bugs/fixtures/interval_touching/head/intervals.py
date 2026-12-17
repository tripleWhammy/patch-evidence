"""Half-open integer intervals."""


def overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Whether [a_start, a_end) and [b_start, b_end) share a point."""
    return a_start <= b_end and b_start <= a_end
