"""Puts names and values from tools and data into words, for the person who has to approve them.

What is shown must not be able to pass for something else, so text of several lines or with spaces
stays recognisable as one value.
"""

import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from difflib import unified_diff
from typing import Any


def words(name: str) -> str:
    """SupportTicket is a support ticket, and in_minutes is in minutes."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").lower()


def label(name: str) -> str:
    return words(name).capitalize()


def value(of: Any) -> str:
    if of is None or of == []:
        return "none"
    if isinstance(of, list) and all(isinstance(one, str) for one in of):
        return ", ".join(value(one) for one in of)
    if isinstance(of, str):
        # The time of asking is not the time of the change.
        if (when := _time(of)) and abs(datetime.now(UTC) - when) < timedelta(minutes=1):
            return "the time of the change"
        if of != "none" and re.fullmatch(r"[A-Za-z0-9@/_.+:-]+", of):
            return of
    # In quotes and on one line, so that somebody's text cannot pass for one of loop's lines.
    return json.dumps(of, ensure_ascii=False)


def is_time(of: Any) -> bool:
    return isinstance(of, str) and _time(of) is not None


def _time(text: str) -> datetime | None:
    if not re.match(r"\d{4}-\d\d-\d\dT", text):
        return None
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def changed_lines(old: str, new: str) -> list[str]:
    """What goes begins with a minus, and what is new with a plus."""
    # Without its first two lines, which name files, and those that say where a change is.
    diff = list(unified_diff(old.splitlines(), new.splitlines(), n=0, lineterm=""))[2:]
    return [line for line in diff if not line.startswith("@@")]


def lines(values: dict[str, Any]) -> str:
    """Everything in values, one below the other. Only what is not set is left out."""
    shown = []
    for name, one in values.items():
        if one is None or one == []:
            continue
        if isinstance(one, str) and len(one.splitlines()) > 1:
            # Marked on each line, for the same reason as the quotes.
            text = "\n".join(f"> {line}" for line in one.splitlines())
            shown.append(f"{label(name)}:\n{text}")
        else:
            shown.append(f"{label(name)}: {value(one)}")
    return "\n".join(shown)


def show_hidden(text: str) -> str:
    """Spell out invisible characters, which could make text read differently than it is."""
    hidden = ("Cc", "Cf", "Zl", "Zp")
    return "".join(
        f"\\u{ord(c):04x}" if unicodedata.category(c) in hidden and c not in "\n\t" else c
        for c in text
    )
