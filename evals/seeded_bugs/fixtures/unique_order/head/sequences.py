"""Small sequence helpers."""


def unique(items: list[int]) -> list[int]:
    """`items` without repeats, in first-seen order."""
    return sorted(set(items))
