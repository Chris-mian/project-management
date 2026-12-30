"""Turning the date a milestone heading states into a calendar day."""

from __future__ import annotations

import re
from datetime import datetime

from ..constants import PLAN_TARGET_DATE_FORMATS

ISO_DATE_PATTERN = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
ISO_DATE_FORMAT = "%Y-%m-%d"
SPACING_PATTERN = re.compile(r"[\s,]+")


def _parsed(*, text: str, date_format: str) -> str | None:
    try:
        return datetime.strptime(text, date_format).date().isoformat()
    except ValueError:
        return None


def target_date(*, text: str | None) -> str | None:
    """The day a target names, as YYYY-MM-DD, or None when it does not state a year.

    A target without a year stays free text: guessing the year would put a milestone on the
    timeline twelve months from where its author meant it.
    """
    if not text:
        return None
    stated = ISO_DATE_PATTERN.search(text)
    if stated is not None:
        return _parsed(text=stated.group(1), date_format=ISO_DATE_FORMAT)
    spaced = SPACING_PATTERN.sub(" ", text).strip()
    for date_format in PLAN_TARGET_DATE_FORMATS:
        found = _parsed(text=spaced, date_format=date_format)
        if found is not None:
            return found
    return None
