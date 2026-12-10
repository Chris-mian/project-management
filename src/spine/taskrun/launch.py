"""Start one background Claude run, detached, with the guard wired in."""

from __future__ import annotations

import functools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..guard.worker import GUARD_LOG_ENV_VAR, PHASE_CARD, POLICY_ENV_VAR, RunPolicy
from ..task.model import now_stamp
from .api import KICK_DISABLED_ENV_VAR, KICK_DISABLED_VALUE
from .config import PhaseLimits
from .constants import PROCESS_CHECK_TIMEOUT_SECONDS
from .state import Run, RunStore

RUNNER_TASK_ENV_VAR = "SPINE_RUNNER_TASK"
# With a rejected key set, the command line would try it before the login.
DROPPED_ENV_VARS = ("ANTHROPIC_API_KEY", "SPINE_TASK_ID")
SPINE_BINARY_NAME = "spine"
PROMPT_FILE_NAME = "prompt.txt"
POLICY_FILE_NAME = "policy.json"
OUTPUT_FILE_NAME = "output.json"
ERROR_FILE_NAME = "error.log"
GUARD_LOG_FILE_NAME = "guard.log"
HOOK_TIMEOUT_SECONDS = 30
HOOK_ON_FAILURE = "block"
SHELL_ENV_VAR = "SHELL"
PATH_ENV_VAR = "PATH"
SHELL_PATH_TIMEOUT_SECONDS = 20
SHELL_PATH_MARKER = "SPINE_PATH="
HOOK_MATCH_ALL = "*"

# Claude denies, without asking, what its own rules do not allow. These let through the tools
# the guard then checks call by call; the guard, not this list, is what restricts a run.
READ_TOOLS: tuple[str, ...] = ("Read", "Grep", "Glob", "Bash", "Agent", "Skill", "ToolSearch")
EDIT_TOOLS: tuple[str, ...] = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A second, independent refusal for the worst cases, in case the guard is ever not loaded.
ALWAYS_DENIED: tuple[str, ...] = (
    "Workflow",
    "WebFetch",
    "CronCreate",
    "RemoteTrigger",
    "Bash(gh pr merge:*)",
    "Bash(gh pr ready:*)",
    "Bash(gh pr close:*)",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh issue create:*)",
    "Bash(gh issue comment:*)",
    "Bash(gh release:*)",
    "Bash(gh workflow:*)",
    "Bash(git push --force:*)",
    "Bash(git push -f:*)",
    "Bash(sudo:*)",
    "Bash(ssh:*)",
    "Bash(scp:*)",
    "Bash(curl:*)",
    "Bash(wget:*)",
    "Bash(kubectl:*)",
    "Bash(aws:*)",
    "Bash(terraform:*)",
    "Bash(cdk:*)",
    "Bash(launchctl:*)",
    "Bash(systemctl:*)",
)


class LaunchError(RuntimeError):
    """The run could not be started."""


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """Everything needed to start one run."""

    task_id: str
    cwd: Path
    prompt: str
    schema: dict[str, object]
    limits: PhaseLimits
    policy: RunPolicy
    session_id: str
    is_resume: bool = False
    worktree: str = ""
    branch: str = ""


class Launcher(Protocol):
    """Starts, checks and stops background runs. Tests pass a fake."""

    def start(self, *, spec: LaunchSpec, runs: RunStore, claude_binary: str) -> Run: ...

    def is_alive(self, *, run: Run) -> bool: ...

    def stop(self, *, run: Run) -> None: ...


@functools.lru_cache(maxsize=1)
def shell_path() -> str:
    """The PATH an interactive shell has. A scheduled job starts with a bare one, and a run
    needs the tools a terminal would find (git, gh, test runners)."""
    current = os.environ.get(PATH_ENV_VAR, "")
    shell = os.environ.get(SHELL_ENV_VAR, "")
    if not shell:
        return current
    try:
        printed = subprocess.run(
            [shell, "-ilc", f'printf "{SHELL_PATH_MARKER}%s\\n" "$PATH"'],
            capture_output=True,
            text=True,
            timeout=SHELL_PATH_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return current
    for line in reversed(printed.stdout.splitlines()):
        if line.startswith(SHELL_PATH_MARKER) and line.removeprefix(SHELL_PATH_MARKER):
            return line.removeprefix(SHELL_PATH_MARKER)
    return current


def spine_binary(*, search_path: str | None = None) -> str:
    """The absolute path of this spine, for the guard hook to call."""
    found = shutil.which(SPINE_BINARY_NAME, path=search_path)
    if found:
        return found
    candidate = Path(sys.argv[0]).resolve()
    if candidate.is_file():
        return str(candidate)
    raise LaunchError("cannot find the spine command the guard hook must call")


def guard_settings(*, spine: str) -> str:
    """Settings for the run: every tool call goes through the guard, which fails closed."""
    command = f"{shlex.quote(spine)} guard worker || exit 2"
    hook = {
        "type": "command",
        "command": command,
        "timeout": HOOK_TIMEOUT_SECONDS,
        # A guard that runs out of time must refuse, not wave the call through.
        "onFailure": HOOK_ON_FAILURE,
    }
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": HOOK_MATCH_ALL, "hooks": [hook]}]}})


def build_command(*, spec: LaunchSpec, claude_binary: str, spine: str) -> list[str]:
    """The `claude -p` command line. The prompt goes in on standard input."""
    allowed = [*READ_TOOLS, *spec.policy.mcp_read]
    denied = list(ALWAYS_DENIED)
    if spec.policy.phase == PHASE_CARD:
        denied += EDIT_TOOLS
    else:
        allowed += EDIT_TOOLS
    session = ["--resume", spec.session_id] if spec.is_resume else ["--session-id", spec.session_id]
    return [
        claude_binary,
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(spec.schema),
        "--model",
        spec.limits.model,
        "--permission-mode",
        "dontAsk",
        "--max-budget-usd",
        f"{spec.limits.max_budget_usd:g}",
        "--settings",
        guard_settings(spine=spine),
        *session,
        "--allowedTools",
        *allowed,
        "--disallowedTools",
        *denied,
    ]


def child_environment(
    *, task_id: str, policy_path: Path, guard_log: Path, search_path: str
) -> dict[str, str]:
    environment = {
        name: value for name, value in os.environ.items() if name not in DROPPED_ENV_VARS
    }
    environment[PATH_ENV_VAR] = search_path
    environment[POLICY_ENV_VAR] = str(policy_path)
    environment[GUARD_LOG_ENV_VAR] = str(guard_log)
    environment[RUNNER_TASK_ENV_VAR] = task_id
    environment[KICK_DISABLED_ENV_VAR] = KICK_DISABLED_VALUE
    return environment


class ProcessLauncher:
    """Runs `claude -p` as a detached process and finds it again by its session id."""

    def start(self, *, spec: LaunchSpec, runs: RunStore, claude_binary: str) -> Run:
        search_path = shell_path()
        binary = shutil.which(claude_binary, path=search_path)
        if not binary:
            raise LaunchError(f"cannot find the `{claude_binary}` command")
        folder = runs.work_dir(task_id=spec.task_id)
        prompt_path = folder / PROMPT_FILE_NAME
        policy_path = folder / POLICY_FILE_NAME
        output_path = folder / OUTPUT_FILE_NAME
        error_path = folder / ERROR_FILE_NAME
        prompt_path.write_text(spec.prompt, encoding="utf-8")
        policy_path.write_text(spec.policy.as_json() + "\n", encoding="utf-8")
        command = build_command(
            spec=spec, claude_binary=binary, spine=spine_binary(search_path=search_path)
        )
        environment = child_environment(
            task_id=spec.task_id,
            policy_path=policy_path,
            guard_log=folder / GUARD_LOG_FILE_NAME,
            search_path=search_path,
        )
        try:
            with (
                prompt_path.open("rb") as prompt,
                output_path.open("wb") as output,
                error_path.open("wb") as errors,
            ):
                process = subprocess.Popen(
                    command,
                    cwd=spec.cwd,
                    env=environment,
                    stdin=prompt,
                    stdout=output,
                    stderr=errors,
                    start_new_session=True,
                )
        except OSError as cause:
            raise LaunchError(f"could not start the run: {cause}") from cause
        return Run(
            task_id=spec.task_id,
            phase=spec.policy.phase,
            pid=process.pid,
            session_id=spec.session_id,
            started_at=now_stamp(),
            cwd=str(spec.cwd),
            output_path=str(output_path),
            error_path=str(error_path),
            policy_path=str(policy_path),
            prompt_path=str(prompt_path),
            worktree=spec.worktree,
            branch=spec.branch,
        )

    def is_alive(self, *, run: Run) -> bool:
        """Whether the process is still this run: same pid, and its session id on the command
        line, so a pid the system has reused for something else does not count."""
        try:
            listed = subprocess.run(
                ["ps", "-p", str(run.pid), "-o", "command="],
                capture_output=True,
                text=True,
                timeout=PROCESS_CHECK_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return listed.returncode == 0 and run.session_id in listed.stdout

    def stop(self, *, run: Run) -> None:
        if not self.is_alive(run=run):
            return
        try:
            os.killpg(os.getpgid(run.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            return
