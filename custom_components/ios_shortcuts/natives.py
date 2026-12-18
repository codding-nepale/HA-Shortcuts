"""What the Shortcuts app itself can be asked to do, and with what.

The phone's own actions — lock the screen, open a page, set the
volume, put something on the clipboard — are not Home Assistant's, and
nothing here has to be told about them by Home Assistant. They are
written straight into the file instead, each one an identifier and a
handful of settings.

The table of which settings each action takes was assembled from real
shortcut files: a key a phone wrote is a key a phone reads. It lives
beside the panel as JSON so that the panel and this end read exactly
the same one, and an action that is not in it is not written at all —
an unknown identifier from a browser has no business reaching a file
anybody installs.

Shortcuts leaves out every setting still at its default, so an action
whose odder settings are missing from the table is still a working
action here: it simply shows fewer of them than the app would.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Beside the panel, because the panel is the other half that needs it.
TABLE_FILE = Path(__file__).parent / "panel" / "natives.json"

# How a setting's value is written. `words` is text the phone may put
# a variable inside, which is what makes {question} work in one.
WORDS = "words"
TEXT = "text"
SWITCH = "switch"
NUMBER = "number"
CHOICE = "choice"
SORTS = (WORDS, TEXT, SWITCH, NUMBER, CHOICE)


def _read() -> dict[str, tuple[dict[str, Any], ...]]:
    """The table, as far as it can be trusted.

    Read once, when the integration is imported, and never again: the
    file ships with the integration and cannot change under it. A file
    that has gone missing or will not parse leaves an empty table —
    the panel then offers no native actions, which is a poorer panel
    but not a broken one.
    """
    try:
        raw = json.loads(TABLE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    listed = raw.get("actions") if isinstance(raw, dict) else None
    if not isinstance(listed, dict):
        return {}
    table: dict[str, tuple[dict[str, Any], ...]] = {}
    for identifier, settings in listed.items():
        if not isinstance(identifier, str) or not isinstance(settings, list):
            continue
        kept: list[dict[str, Any]] = []
        for one in settings:
            if not isinstance(one, dict):
                continue
            key = one.get("k")
            sort = one.get("t")
            if not isinstance(key, str) or sort not in SORTS:
                continue
            made: dict[str, Any] = {
                "key": key,
                "sort": sort,
                "label": str(one.get("l") or key),
                "whole": bool(one.get("w")),
            }
            if sort == CHOICE:
                choices = [str(each) for each in one.get("c") or []]
                if not choices:
                    continue
                made["choices"] = tuple(choices)
            kept.append(made)
        table[identifier] = tuple(kept)
    return table


TABLE = _read()


def known(identifier: str) -> bool:
    """Whether this is an action this end will write."""
    return identifier in TABLE


def fields(identifier: str) -> tuple[dict[str, Any], ...]:
    """The settings that action takes, in the order to show them."""
    return TABLE.get(identifier, ())


def field(identifier: str, key: str) -> dict[str, Any] | None:
    """One setting of one action, or nothing if it has no such thing."""
    for one in fields(identifier):
        if one["key"] == key:
            return one
    return None
