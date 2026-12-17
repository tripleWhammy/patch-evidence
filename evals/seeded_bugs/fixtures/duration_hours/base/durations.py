"""Durations as clock text."""


def clock_text(seconds: int) -> str:
    """`seconds` as H:MM:SS."""
    minutes, secs = divmod(max(0, seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"
