"""Who may edit a document."""


def can_edit(is_owner: bool, is_admin: bool, locked: bool) -> bool:
    """Admins may always edit; owners only while the document is unlocked."""
    return is_admin or (is_owner and not locked)
