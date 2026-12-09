"""Limits and fixed names used only by the Stop hook helper.

The shared thresholds (3 and 8 tool calls, 40 lines) live in `spine.constants`. These are
the ones only this package reads; the lead may move them into `constants.py` later.
"""

from __future__ import annotations

# How much of the transcript's tail is read to find where this turn began. A turn longer
# than this is counted from what fits (a lower bound) and the freshness check is skipped.
TRANSCRIPT_TAIL_MAX_BYTES = 8 * 1024 * 1024
TRANSCRIPT_TAIL_CHUNK_BYTES = 64 * 1024

# Task Log entries are stamped to the second while transcript times carry milliseconds, so
# a `step` entry in the same second as the turn's first message must not count as stale.
STEP_ENTRY_TOLERANCE_SECONDS = 1.0

# The Log event `spine task step` writes: `- <timestamp> step <step>`. Only this entry counts
# as the task being updated this turn; writes by hooks or spine itself (go from the prompt
# hook, card feedback, taskfresh) carry other events.
STEP_LOG_EVENT = "step"

# A user entry whose text starts with this is Claude Code feeding a Stop block back to the
# model: the same turn continues, it does not start a new one.
STOP_FEEDBACK_PREFIX = "Stop hook feedback"

# Per-session record of the last turn this hook blocked, so it never blocks one turn twice
# even if `stop_hook_active` is missing from the input.
BLOCK_MARKER_DIR_NAME = "taskstop"
BLOCK_MARKER_SUFFIX = ".turn"

# Labels shaped like `A4` that are well-known names, not labels made up in a reply.
WELL_KNOWN_LABELS = frozenset(
    {
        "S3", "Q1", "Q2", "Q3", "Q4", "H1", "H2", "M1", "M2", "M3", "M4", "V8", "X11",
        "L1", "L2", "L3", "P0", "P1", "P2", "P3", "B2", "C4",
    }
)  # fmt: skip
# One unexplained letter label is most often a product name (`Cloudflare R2`); this many
# distinct ones look like a label scheme the reply made up.
MIN_UNEXPLAINED_LETTER_LABELS = 2
# Letters used as task id prefixes (`T42` on the Mac, `D7` on the devbox).
TASK_ID_LETTERS = frozenset({"T", "D"})
# `W38` is an ISO week number.
WEEK_LETTER = "W"
# `P0`–`P3` are priorities.
PRIORITY_LETTER = "P"
PRIORITY_MAX_DIGIT = 3

# Asked-about words: lines longer than this are not words and are ignored.
ASKED_WORD_MAX_CHARS = 60
ASKED_WORDS_MAX_FILE_BYTES = 64 * 1024
