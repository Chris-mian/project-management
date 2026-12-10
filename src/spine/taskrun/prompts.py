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

WORK_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": list(OUTCOMES)},
        "result": {
            "type": "string",
            "description": "Result, Checked how (command and output), Not checked.",
        },
        "pr_url": {"type": "string", "description": "The draft pull request, or empty."},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["outcome", "result", "pr_url", "questions"],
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
    "replies: this text is filed and read later."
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
3. Write the card, in this order: Understood, Done means (as `- [ ]` lines), Plan, Won't do,
   Need from you, Read / Not read. If the request can be read two ways, say both under
   "Need from you" and name the one you would do. Under "Not read", list what you could not
   read, including anything the guard refused.
4. Size: `small` when the work is read-only or easy to undo; `big` when it changes code in a
   shared repository, sends or posts anything, or can be read two ways.
5. Repo: when the work would change code, the key of the repository it lives in, one of:
   {repos}. Otherwise an empty string.

{PLAIN_WRITING}

Your final reply is the JSON object and nothing else.
"""


def _place_and_finish(*, cwd: Path, results_dir: Path, branch: str, base: str) -> tuple[str, str]:
    """Where the run is and how it ends: a code task ends in a draft pull request, any other
    kind in files under the results folder."""
    if branch:
        place = (
            f"You are in {cwd}, a fresh git worktree on branch `{branch}`, cut from `{base}`. "
            "Stay on this branch."
        )
        finish = (
            "Finish a code change this way: tests and lint pass, commit, "
            f"`git push -u origin {branch}`, then open a draft pull request with the gh "
            "command and its --draft flag. Its body has Summary, Risk and Test plan: write "
            f"the body to a file under {results_dir} and pass it with --body-file. Put the "
            "pull request's address in `pr_url`."
        )
        return place, finish
    place = f"You are in {cwd}. This task changes no code here; treat it as read-only."
    finish = (
        f"What you produce goes in files under {results_dir}: the findings, the document "
        "draft, or the message draft. A message is never sent: the task ends with the "
        "draft. Name the files in `result`."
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
) -> str:
    """Tell a run to do `task` as its approved card says."""
    writable = ", ".join(str(root) for root in roots)
    place, finish = _place_and_finish(cwd=cwd, results_dir=results_dir, branch=branch, base=base)
    tests = ", ".join(f"`{command}`" for command in test_commands) or "none listed"
    task_id = task.task_id
    return f"""You are doing task {task_id} for Chris in the background. He approved the card below. {NOBODY_HOME}

<task>
{render_task(task=task)}
</task>

{place} You may create or change files only inside: {writable}.

What the guard allows in the shell: commands that read; `git add`, `git commit`, `git merge
origin/<branch>` and a push of this branch only; opening a draft pull request; and these test
and lint commands: {tests}. It refuses `$`, backticks, here-documents, braces and subshells in
a command: write a commit message as `git commit -m "title" -m "body"`.

Never merge, deploy, post or comment anywhere, change a feature gate, touch production data,
or write to a ticket tracker.

The approved card is the plan. Skip any "wait for human approval" step your standing
instructions describe, and do not start a multi-agent workflow.

After each real step, record it:
  spine task step --id {task_id} --result "<result so far>" --missing "<what is still missing>"
Its output may end with "New from Chris:". Read those lines and follow them.

When only Chris can unblock something:
  spine task ask --id {task_id} --question "<the question, with what you would do by default>"
then carry on with everything that does not depend on the answer.

{finish}

Final reply, the JSON object and nothing else: `outcome` is `done` when every "Done means"
line on the card is met and checked, `needs_you` when what is left waits on Chris, `failed`
otherwise. `result` says what was done, how it was checked (the command and what it printed)
and what was not checked. {PLAIN_WRITING}
"""


def resume_prompt(*, task_id: str, messages: Sequence[str]) -> str:
    """What a run that already knows the task is told when Chris sends more."""
    listed = "\n".join(f"- {line}" for line in messages)
    return f"""Chris sent this about task {task_id}, newest last:
{listed}

Act on it under the same rules as before, then give the same final JSON object.
"""
