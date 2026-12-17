"""Axis-aligned rectangles anchored at the origin."""


class Rect:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height

    def contains(self, x: int, y: int) -> bool:
        """Whether the point lies inside the rectangle or on its edge."""
        return 0 <= x <= self.width and 0 <= y <= self.height
