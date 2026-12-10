"""The board as terminal text, in the layout of the product doc."""

from __future__ import annotations

from .board import EXPANDED_GROUPS, Board, BoardGroup, BoardRow

TITLE_WIDTH = 34
GOAL_WIDTH = 16
TICKET_WIDTH = 9
ID_WIDTH = 5
COLUMN_GAP = "  "
FOLDED_GAP = "   "
NO_GOAL = "no goal yet"
NO_TICKET = "none"
STALE_MARK = "STALE"
ELLIPSIS = "…"
PERCENT = 100
SUGGESTED_STEP = "suggested"
SAID_WIDTH = 110
SAID_INDENT = " " * (ID_WIDTH + len(COLUMN_GAP))


def _fit(*, text: str, width: int) -> str:
    clipped = text if len(text) <= width else text[: width - 1] + ELLIPSIS
    return clipped.ljust(width)


def _tail(*, row: BoardRow) -> str:
    """The status clause, then machine, age and the stale mark when known."""
    parts = [row.status]
    if row.machine:
        parts.append(row.machine)
    if row.age:
        parts.append(f"updated {row.age}")
    if row.stale:
        parts.append(STALE_MARK)
    return " · ".join(parts)


def _said_line(*, row: BoardRow) -> str:
    """What was typed, on one line. A suggestion's title is a guess; this is the sentence."""
    said = " ".join(row.request.split())
    clipped = said if len(said) <= SAID_WIDTH else said[: SAID_WIDTH - 1] + ELLIPSIS
    return f'{SAID_INDENT}you said: "{clipped}"'


def render_row(*, row: BoardRow) -> str:
    line = _columns(row=row)
    if row.step == SUGGESTED_STEP and row.request:
        return line + "\n" + _said_line(row=row)
    return line


def _columns(*, row: BoardRow) -> str:
    return COLUMN_GAP.join(
        (
            _fit(text=row.task_id, width=ID_WIDTH),
            _fit(text=row.title, width=TITLE_WIDTH),
            _fit(text=row.goal or NO_GOAL, width=GOAL_WIDTH),
            _fit(text=row.ticket or NO_TICKET, width=TICKET_WIDTH),
            _tail(row=row),
        )
    ).rstrip()


def _heading(*, group: BoardGroup) -> str:
    return f"{group.label.upper()} ({len(group.rows)})"


def _feedback_line(*, board: Board) -> str:
    if not board.feedback_by_kind:
        return "Cards accepted without changes: none accepted yet"
    shares = []
    for entry in board.feedback_by_kind:
        percent = round((entry.share or 0) * PERCENT)
        shares.append(f"{entry.kind} {entry.unchanged}/{entry.accepted} ({percent}%)")
    return "Cards accepted without changes: " + ", ".join(shares)


def render_board(*, board: Board, show_all: bool = False) -> str:
    """Busy groups row by row; the rest folded into one line unless `show_all`."""
    lines: list[str] = []
    folded: list[str] = []
    for group in board.groups:
        if not show_all and group.key not in EXPANDED_GROUPS:
            folded.append(_heading(group=group))
            continue
        lines.append(_heading(group=group))
        lines.extend(render_row(row=row) for row in group.rows)
        lines.append("")
    if folded:
        lines.append(FOLDED_GAP.join(folded))
        lines.append("")
    lines.append(_feedback_line(board=board))
    lines.append(
        f"Tiny: {board.tiny_count}   No card: {board.waived_count}   "
        + f"Tasks on file: {board.total_count}"
    )
    return "\n".join(lines)
