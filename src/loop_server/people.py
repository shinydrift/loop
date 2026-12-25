"""Who someone is: their email address, which is the same in every system."""

import re


def as_person(email: str) -> str | None:
    """The address in the one form used everywhere, or None if it is not one."""
    email = email.strip().lower()
    return email if re.fullmatch(r"[^@\s<>|,]{1,64}@[a-z0-9.-]+\.[a-z0-9-]{2,}", email) else None
