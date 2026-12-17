"""Page arithmetic."""


def page_count(total: int, size: int) -> int:
    """How many pages of `size` items are needed for `total` items."""
    if total <= 0 or size <= 0:
        return 0
    return (total + size - 1) // size
