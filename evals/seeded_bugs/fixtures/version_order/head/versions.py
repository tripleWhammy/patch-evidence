"""Dotted version numbers."""


def is_newer(candidate: list[int], current: list[int]) -> bool:
    """Whether `candidate` is a later version than `current`."""
    return [str(part) for part in candidate] > [str(part) for part in current]
