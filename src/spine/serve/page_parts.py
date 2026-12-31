"""The features on the dashboard page beyond its base, in the order they are joined on."""

from __future__ import annotations

from .page_home import HOME_VIEW
from .page_lead_plans import LEAD_PLANS
from .page_part import PagePart
from .page_project import PROJECT_PAGE
from .page_receipt import START_RECEIPT
from .page_stalled import STALLED_WORK

# Stalled work comes before the plans to approve, so it is drawn first on Home.
PARTS: tuple[PagePart, ...] = (PROJECT_PAGE, START_RECEIPT, HOME_VIEW, STALLED_WORK, LEAD_PLANS)


def styles() -> str:
    """Every part's style rules, in list order."""
    return "".join(part.style for part in PARTS)


def scripts() -> str:
    """Every part's script, in list order."""
    return "".join(part.script for part in PARTS)


def views() -> str:
    """Every part's view markup, in list order."""
    return "".join(part.view for part in PARTS)


def nav_entries(*, first: bool) -> tuple[str, ...]:
    """The rail entries that go above the task filters, or the ones that go last."""
    return tuple(part.nav for part in PARTS if part.nav and part.nav_first is first)
