"""What a background run is told, and the shape of the answer it must give."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ..constants import TASK_KINDS, TASK_UNSET
from ..task.model import Task, render_task
from .constants import CARD_SIZES, OUTCOMES

CARD_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "At most 80 characters, plain words."},
        "kind": {"type": "string", "enum": [kind for kind in TASK_KINDS if kind != TASK_UNSET]},
        "size": {"type": "string", "enum": list(CARD_SIZES)},
        "goal": {"type": "string", "description": "The project it serves, or an empty string."},
        "repo": {"type": "string", "description": "A repo key from the list, or an empty string."},
        "card": {"type": "string", "description": "The card, as markdown."},
    },
    "required": ["title", "kind", "size", "goal", "repo", "card"],
    "additionalProperties": False,
}

# One question for Chris, as a brief he can answer once. Empty strings and lists when unused.
QUESTION_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "One line Chris can answer."},
        "recommendation": {"type": "string", "description": "The answer you would pick."},
        "options": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The possible answers, at most five, the recommended one first.",
        },
        "if_wrong": {"type": "string", "description": "What a wrong answer would cost."},
        "blocks": {"type": "string", "description": "What waits on the answer."},
        "details": {"type": "string", "description": "One more sentence, only if needed."},
        "required": {
            "type": "boolean",
            "description": "True when go and done must wait for this answer.",
        },
    },
    "required": [
        "question",
        "recommendation",
        "options",
        "if_wrong",
        "blocks",
        "details",
        "required",
    ],
    "additionalProperties": False,
}

WORK_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": list(OUTCOMES)},
        "result": {
            "type": "string",
            "description": "One sentence with the outcome, then at most six short bullets.",
        },
        "pr_title": {
            "type": "string",
            "description": "For a code change: the pull request's title. Otherwise empty.",
        },
        "pr_body": {
            "type": "string",
            "description": "For a code change: Summary, Risk and Test plan. Otherwise empty.",
        },
        "questions": {
            "type": "array",
            "items": QUESTION_SCHEMA,
            "description": "Only what the task cannot be finished without. Usually empty.",
        },
    },
    "required": ["outcome", "result", "pr_title", "pr_body", "questions"],
    "additionalProperties": False,
}

NOBODY_HOME = (
    "Nobody is at the keyboard. Never ask a question and wait, never stop for approval. "
    "A guard checks every tool call and refuses what this run may not do, with the reason; "
    "when it refuses, do not try another way around it."
)
PLAIN_WRITING = (
    "Write in plain, full sentences that someone without the code open can follow. No labels "
    "you made up, and no clipped fragment style, even if other instructions ask for terse "
    "replies: this text is filed and read later. Keep it short: Chris reads it in a narrow "
    "row on a board, so say each thing once and leave out how you got there."
)
CARD_SHAPE = (
    "Every card has these lines, in this order: `Problem:` the bigger problem this task sits "
    "in, as context, in one or two sentences. `Goal:` what this card sets out to solve. "
    "`How:` the approach in a few plain sentences. `Success criteria:` `- [ ]` lines for what "
    "Chris receives and how he can tell it is done. `Open questions:` only real ones, written "
    "as questions; leave the line out when there are none. No other lines: no files, line "
    "numbers, step lists, or lists of what you read. "
    "Every fact on the card must be checked in this run against where it comes from (the "
    "file, ticket, pull request or doc): read it before you write it. Anything you could not "
    "check goes under Open questions as a question, never as a fact. If the request can be "
    "read two ways, ask under Open questions and name the reading you would take."
)
SMALL_CARD = (
    CARD_SHAPE
    + " A `small` task gets one sentence per line and at most two Success criteria lines, "
    + 'under 100 words in all. The kind\'s "must also state" lines do not go on a small card.'
)
BIG_CARD = (
    CARD_SHAPE
    + " A `big` task gets at most three short sentences per line. Use the kind's \"must also "
    + 'state" lines as checks before writing; put one on the card only when it changes the plan.'
)
SHORT_RESULT = (
    "`result` starts with the outcome in one sentence. Then at most six short bullets: what "
    "changed, how it was checked (the command and the one line it printed), and what was not "
    "checked and why. Nothing else."
)
REAL_QUESTIONS = (
    "`questions` holds only what the task cannot be finished without. Something you would "
    "do by default is not a question: do it, and say so in one bullet of `result`. Never ask "
    "Chris to run a command, and never ask whether to fix something outside the card: one "
    "bullet naming it is enough."
)
SHELL_LIMITS = (
    "This shell cannot open a network port on this machine or reach a local service such as "
    "a database. Tests that need one cannot run here: run the rest, and name the ones left "
    "out in one bullet. Judge lint and tests by what your change touches; a failure that is "
    "already there without your change is one bullet, not a reason to stop."
)


def _messages_block(*, lines: Sequence[str]) -> str:
    if not lines:
        return ""
    listed = "\n".join(f"- {line}" for line in lines)
    return (
        "\nChris has since sent this, newest last. It overrides the card where they differ:\n"
        f"{listed}\n"
    )


def _said_line(*, task: Task) -> str:
    parts = [f"Sent {task.field(key='said_at') or task.created_at}"]
    if task.field(key="said_in"):
        parts.append(f"from {task.field(key='said_in')}")
    return " ".join(parts) + "."


def card_prompt(
    *, task: Task, cards_dir: Path, repo_keys: Sequence[str], corrections: Sequence[str]
) -> str:
    """Ask for a card for `task`; `corrections` are what Chris said about an earlier card."""
    earlier = (
        f"\nThe card you wrote before:\n<earlier_card>\n{task.card}\n</earlier_card>\n"
        if task.has_card
        else ""
    )
    repos = ", ".join(repo_keys) if repo_keys else "(none configured)"
    return f"""You are preparing a task card for Chris. {NOBODY_HOME}

This run only reads: code, docs, git history, GitHub and the read tools you were given. Do not
start the work itself.

Task {task.task_id}, exactly as Chris sent it:
<request>
{task.request}
</request>
{_said_line(task=task)}
{earlier}{_messages_block(lines=corrections)}
What to do:
1. Read {cards_dir}/_layouts.md. Decide the kind, then read {cards_dir}/<kind>.md and follow
   its "must also state" lines and its checklists.
2. Find out what the task is really about. Read the owning docs first (the module's AGENTS.md,
   the project's docs), then the code. Do not rebuild a domain model from code alone.
3. Size: `small` when the work is read-only or easy to undo; `big` when it changes code in a
   shared repository, sends or posts anything, or can be read two ways.
4. Write the card to fit the size. {SMALL_CARD}
   {BIG_CARD}
5. Repo: when the work would change code, the key of the repository it lives in, one of:
   {repos}. Otherwise an empty string.

{PLAIN_WRITING}

Your final reply is the JSON object and nothing else.
"""


FULL_TRUST_RULES = (
    "Your shell is not sandboxed and no command list applies: use any tool and command the "
    + "work needs. A guard still stops a few things outright: merging a pull request or "
    + "pushing to the base branch of a repository that is not the owner's own, deploying or "
    + "publishing, posting to other people (chat, email, comments or reviews on someone "
    + "else's pull request), changing a feature gate, experiment or dynamic config, writing to "
    + "production data, and a production database query without a statement timeout of at "
    + "most five minutes. Writing to the issue tracker is allowed. When the guard stops "
    + "something it records a question for the owner; do not try another way around it."
)
LOCKED_PUSH = (
    "Do not push and do not open a pull request: your shell has no "
    + "login for that. Once you finish, the runner pushes the branch and opens the "
    + "draft pull request"
)
FULL_TRUST_PUSH = (
    "You may push this branch yourself and open a draft pull request. Either way, once you "
    + "finish, the runner pushes the branch and opens the draft pull request, if there is none,"
)


def _place_and_finish(
    *,
    cwd: Path,
    results_dir: Path,
    branch: str,
    base: str,
    reading_root: Path,
    is_full_trust: bool = False,
) -> tuple[str, str]:
    """Where the run is and how it ends: a code task ends in commits the runner then pushes
    as a draft pull request, any other kind in files under the results folder."""
    if branch:
        place = (
            f"You are in {cwd}, a fresh git worktree on branch `{branch}`, cut from `{base}`. "
            "Stay on this branch."
        )
        push = FULL_TRUST_PUSH if is_full_trust else LOCKED_PUSH
        finish = (
            "Finish a code change this way: tests and lint pass for what you changed, as "
            "far as this shell can run them, then commit everything on "
            f"this branch. {push} from `pr_title` and `pr_body` in your final reply; "
            "`pr_body` has Summary, Risk and Test plan."
        )
        return place, finish
    place = (
        f"You are in {cwd}, this task's results folder. The repositories and documents are "
        f"under {reading_root}: read them by their full path. This task changes no code."
    )
    finish = (
        f"What you produce goes in files under {results_dir}: the findings, the document "
        "draft, or the message draft. A message is never sent: the task ends with the "
        "draft. Name the files in `result`, and leave `pr_title` and `pr_body` empty."
    )
    return place, finish


def work_prompt(
    *,
    task: Task,
    cwd: Path,
    roots: Sequence[Path],
    results_dir: Path,
    branch: str,
    base: str,
    test_commands: Sequence[str],
    reading_root: Path,
    domains: Sequence[str] = (),
    is_full_trust: bool = False,
) -> str:
    """Tell a run to do `task` as its approved card says."""
    writable = ", ".join(str(root) for root in roots)
    place, finish = _place_and_finish(
        cwd=cwd,
        results_dir=results_dir,
        branch=branch,
        base=base,
        reading_root=reading_root,
        is_full_trust=is_full_trust,
    )
    tests = ", ".join(f"`{command}`" for command in test_commands) or "none listed"
    network = f"only {', '.join(domains)}" if domains else "nothing"
    task_id = task.task_id
    if is_full_trust:
        rules = f"{place} Keep your changes inside: {writable}.\n\n{FULL_TRUST_RULES}"
        limits = ""
    else:
        rules = f"""{place} You may create or change files only inside: {writable}.

Your shell is sandboxed: it can write only inside those folders, cannot read where logins are
kept, and reaches {network} on the network. Inside that, the guard allows commands that read;
`git add`, `git commit` and `git merge origin/<branch>`; and these test and lint commands:
{tests}. It refuses `$`, backticks, here-documents, braces and subshells in a command: write a
commit message as `git commit -m "title" -m "body"`.

Never merge, deploy, post or comment anywhere, change a feature gate, touch production data,
or write to a ticket tracker."""
        limits = f"\n{SHELL_LIMITS}\n"
    return f"""You are doing task {task_id} for Chris in the background. He approved the card below. {NOBODY_HOME}

<task>
{render_task(task=task)}
</task>

{rules}

The approved card is the plan. Skip any "wait for human approval" step your standing
instructions describe, and do not start a multi-agent workflow.

After each real step, rewrite {results_dir}/progress.md in at most twelve lines: what is
done, how it was checked, and what is still missing. Chris reads that file on his board while
you work.

When only Chris can unblock something, carry on with everything that does not depend on the
answer, and put the question in `questions` in your final reply. {REAL_QUESTIONS}
{limits}
{finish}

Final reply, the JSON object and nothing else: `outcome` is `done` when the work on the card
is finished and checked as far as this shell allows, `needs_you` when it cannot be finished
without an answer from Chris, `failed` otherwise. {SHORT_RESULT} {PLAIN_WRITING}
"""


def resume_prompt(*, task_id: str, messages: Sequence[str]) -> str:
    """What a run that already knows the task is told when Chris sends more."""
    listed = "\n".join(f"- {line}" for line in messages)
    return f"""Chris sent this about task {task_id}, newest last:
{listed}

Act on it under the same rules as before, then give the same final JSON object.
"""
