"""URL slugs."""

import re


def slugify(title: str) -> str:
    """Lower-case words of `title` joined by hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
