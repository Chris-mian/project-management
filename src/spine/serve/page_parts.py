"""What one feature adds to the dashboard page: style, script, view and rail entry.

``page.render_page`` joins every part in ``PARTS`` onto the base page, in list order.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PagePart:
    """One feature's share of the page; an empty field adds nothing.

    ``script`` runs after the base script, inside the same ``<script>`` element. ``nav_first``
    puts the rail entry above the task filters; otherwise it goes last.
    """

    name: str
    style: str = ""
    script: str = ""
    view: str = ""
    nav: str = ""
    nav_first: bool = False


PARTS: tuple[PagePart, ...] = ()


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
