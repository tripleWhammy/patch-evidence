from access import can_edit


def test_owner_edits_an_unlocked_document() -> None:
    assert can_edit(True, False, False)
    assert not can_edit(False, False, False)
