"""What one feature adds to the dashboard page: style, script, view and rail entry."""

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
