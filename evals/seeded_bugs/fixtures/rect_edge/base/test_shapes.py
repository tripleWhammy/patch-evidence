from shapes import Rect


def test_contains_an_inner_point_only() -> None:
    assert Rect(4, 4).contains(1, 1)
    assert not Rect(4, 4).contains(9, 9)
