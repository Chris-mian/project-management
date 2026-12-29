"""Ticket ids as plan documents and task files write them."""

from __future__ import annotations

import re

TICKET_PATTERN = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9}-\d+)(?![A-Za-z0-9])")


def tickets_in(*, text: str) -> tuple[str, ...]:
    """Every ticket id in `text`, once each, in reading order; a ticket URL yields its id."""
    return tuple(dict.fromkeys(TICKET_PATTERN.findall(text)))
