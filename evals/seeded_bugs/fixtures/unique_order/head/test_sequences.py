from sequences import unique


def test_unique_drops_repeats() -> None:
    assert unique([1, 1, 2]) == [1, 2]
