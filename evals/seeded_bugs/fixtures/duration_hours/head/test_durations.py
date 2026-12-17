from durations import clock_text


def test_clock_text_under_an_hour() -> None:
    assert clock_text(75) == "0:01:15"
