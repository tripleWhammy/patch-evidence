from pagination import page_count


def test_page_count_with_a_partial_page() -> None:
    assert page_count(5, 2) == 3
