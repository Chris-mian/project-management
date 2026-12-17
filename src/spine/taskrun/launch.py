"""Start one background Claude run, detached, behind two walls.

The guard checks every tool call before it runs. The sandbox, which the operating system
enforces, limits what the run's shell can write, read and reach whatever the guard thought of
the command. Neither trusts the other.

Under full trust there is one wall: no sandbox, no allow list, a permission mode that never
asks, and the guard hook, which refuses only the hard stops.
"""

from __future__ import annotations

import functools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..guard.worker import (
    GUARD_LOG_ENV_VAR,
    PHASE_CARD,
    POLICY_ENV_VAR,
    SECRET_DIRS,
    SECRET_FILES,
    SECRET_NAME_PATTERNS,
    RunPolicy,
)
from ..task.model import now_stamp
from .api import KICK_DISABLED_ENV_VAR, KICK_DISABLED_VALUE
from .config import PhaseLimits
from .constants import PROCESS_CHECK_TIMEOUT_SECONDS
from .state import Run, RunStore

RUNNER_TASK_ENV_VAR = "SPINE_RUNNER_TASK"
# With a rejected key set, the command line would try it before the login.
DROPPED_ENV_VARS = ("ANTHROPIC_API_KEY", "SPINE_TASK_ID")
# The run is started by a small shell that, once the run ends, starts a runner pass that
# waits for the shell to exit and then files the result: no wait for the next minute.
# The pass drops the variables that mark a process as part of a run.
#
# First the shell waits for the run file to name its own pid, and exits without starting the
# run if it never does: a pass stopped between starting the shell and saving the file leaves
# no record, the next pass starts the task again, and only that second run goes ahead.
SETTLE_SHELL = "/bin/sh"
CONFIRM_WAIT_SECONDS = 30
CONFIRM_POLL_SECONDS = "0.1"
CONFIRM_POLLS_PER_SECOND = 10
RUN_MARKER_ENV_VARS = (
    POLICY_ENV_VAR,
    GUARD_LOG_ENV_VAR,
    RUNNER_TASK_ENV_VAR,
    KICK_DISABLED_ENV_VAR,
)
SETTLE_SCRIPT = (
    'spine="$1"; run_file="$2"; polls="$3"; shift 3; '
    + 'until grep -Eq "\\"pid\\": $$([^0-9]|\\$)" "$run_file" 2>/dev/null; do '
    + 'polls=$((polls - 1)); [ "$polls" -gt 0 ] || exit 0; '
    + f"sleep {CONFIRM_POLL_SECONDS}; done; "
    + '"$@"; status=$?; '
    + "env "
    + " ".join(f"-u {name}" for name in RUN_MARKER_ENV_VARS)
    + ' "$spine" taskrun tick --after-pid "$$" </dev/null >/dev/null 2>&1 & '
    + 'exit "$status"'
)
SETTLE_SCRIPT_NAME = "spine-run"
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
# Never asks and allows every tool; PreToolUse hooks still run, and a hook that exits 2 still
# blocks the call. The selftest proves both before any fully trusted run starts.
FULL_TRUST_PERMISSION_MODE = "bypassPermissions"
LOCKED_PERMISSION_MODE = "dontAsk"
# The shell a run's commands go through. The guard reads commands as this shell would.
RUN_SHELL_ENV_VAR = "CLAUDE_CODE_SHELL"
RUN_SHELL = "/bin/bash"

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
    "Bash(security:*)",
)


class LaunchError(RuntimeError):
    """The run could not be started."""


@dataclass(frozen=True, slots=True)
class Sandbox:
    """What the run's shell may touch. By default it reads and writes only the folder it
    starts in (and the system outside the home folder), and reaches no network."""

    write: tuple[str, ...] = ()
    read_only: tuple[str, ...] = ()
    # Folders under the home folder it may read: the repositories, and the tools it runs.
    read: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    # Tests that talk to a database on this machine need its ports.
    is_local_network_open: bool = False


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
    sandbox: Sandbox = field(default_factory=Sandbox)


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


def _absolute(*, paths: Sequence[str]) -> list[str]:
    return [str(Path(path).expanduser()) for path in paths]


def _below_home(*, paths: Sequence[str]) -> list[str]:
    """`paths` without the home folder or anything above it: allowing those would undo the
    rule that hides the home folder."""
    home = Path.home()
    return [path for path in _absolute(paths=paths) if not home.is_relative_to(path)]


def _hidden(*, readable: Sequence[str]) -> list[str]:
    """What the shell cannot read: the home folder, where logins are kept, and files named
    like secrets anywhere it may otherwise read."""
    named = [
        f"{root}/{depth}{pattern}"
        for root in readable
        for pattern in SECRET_NAME_PATTERNS
        for depth in ("", "**/")
    ]
    return [str(Path.home()), *_absolute(paths=(*SECRET_DIRS, *SECRET_FILES)), *named]


def sandbox_settings(*, sandbox: Sandbox, cwd: Path) -> dict[str, object]:
    """The shell runs sandboxed or not at all. The folder it starts in keeps its own
    environment files readable: the repository's tests need them."""
    readable = _below_home(paths=sandbox.read)
    filesystem: dict[str, object] = {
        "denyRead": _hidden(readable=readable),
        "allowRead": [*_below_home(paths=[str(cwd)]), *readable],
    }
    if sandbox.write:
        filesystem["allowWrite"] = _absolute(paths=sandbox.write)
    if sandbox.read_only:
        filesystem["denyWrite"] = _absolute(paths=sandbox.read_only)
    settings: dict[str, object] = {
        "enabled": True,
        "allowUnsandboxedCommands": False,
        "failIfUnavailable": True,
        "filesystem": filesystem,
    }
    network: dict[str, object] = {}
    if sandbox.domains:
        network["allowedDomains"] = list(sandbox.domains)
    if sandbox.is_local_network_open:
        network["allowLocalBinding"] = True
    if network:
        settings["network"] = network
    return settings


def guard_hooks(*, spine: str) -> dict[str, object]:
    """Every tool call goes through the guard, which fails closed."""
    command = f"{shlex.quote(spine)} guard worker || exit 2"
    hook = {
        "type": "command",
        "command": command,
        "timeout": HOOK_TIMEOUT_SECONDS,
        # A guard that runs out of time must refuse, not wave the call through.
        "onFailure": HOOK_ON_FAILURE,
    }
    return {"PreToolUse": [{"matcher": HOOK_MATCH_ALL, "hooks": [hook]}]}


def run_settings(
    *,
    spine: str,
    sandbox: Sandbox,
    cwd: Path,
    with_guard: bool = True,
    is_full_trust: bool = False,
) -> str:
    """Settings for one run. `with_guard` is off only for the test that the sandbox holds
    when the guard is not there. Under full trust the sandbox is switched off outright, so a
    sandbox in the user's own settings does not apply either."""
    sandbox_part = (
        {"enabled": False} if is_full_trust else sandbox_settings(sandbox=sandbox, cwd=cwd)
    )
    settings: dict[str, object] = {"sandbox": sandbox_part}
    if with_guard:
        settings["hooks"] = guard_hooks(spine=spine)
    return json.dumps(settings)


def build_command(
    *, spec: LaunchSpec, claude_binary: str, spine: str, with_guard: bool = True
) -> list[str]:
    """The `claude -p` command line. The prompt goes in on standard input."""
    is_full_trust = spec.policy.is_full_trust
    allowed = [*READ_TOOLS, *spec.policy.mcp_read]
    denied = list(ALWAYS_DENIED)
    if spec.policy.phase == PHASE_CARD:
        denied += EDIT_TOOLS
    else:
        allowed += EDIT_TOOLS
    # Under full trust every tool is allowed: the guard alone refuses, and only hard stops.
    tool_rules = [] if is_full_trust else ["--allowedTools", *allowed, "--disallowedTools", *denied]
    mode = FULL_TRUST_PERMISSION_MODE if is_full_trust else LOCKED_PERMISSION_MODE
    session = ["--resume", spec.session_id] if spec.is_resume else ["--session-id", spec.session_id]
    budget = spec.limits.max_budget_usd
    spend_limit = ["--max-budget-usd", f"{budget:g}"] if budget > 0 else []
    settings = run_settings(
        spine=spine,
        sandbox=spec.sandbox,
        cwd=spec.cwd,
        with_guard=with_guard,
        is_full_trust=is_full_trust,
    )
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
        mode,
        *spend_limit,
        "--settings",
        settings,
        *session,
        *tool_rules,
    ]


def settle_when_done(
    *, command: list[str], spine: str, run_file: Path, confirm_seconds: int = CONFIRM_WAIT_SECONDS
) -> list[str]:
    """`command` run by a shell that first waits up to `confirm_seconds` for `run_file` to
    name the shell's pid (and exits without running anything if it never does), then starts
    a runner pass once the command has ended."""
    polls = max(1, confirm_seconds * CONFIRM_POLLS_PER_SECOND)
    return [
        SETTLE_SHELL,
        "-c",
        SETTLE_SCRIPT,
        SETTLE_SCRIPT_NAME,
        spine,
        str(run_file),
        str(polls),
        *command,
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
    if Path(RUN_SHELL).is_file():
        environment[RUN_SHELL_ENV_VAR] = RUN_SHELL
    return environment


class ProcessLauncher:
    """Runs `claude -p` as a detached process and finds it again by its session id.

    The process does nothing until the caller saves the returned run in `runs`; see
    SETTLE_SCRIPT."""

    def __init__(self, *, confirm_seconds: int = CONFIRM_WAIT_SECONDS) -> None:
        self.confirm_seconds = confirm_seconds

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
        if spec.policy.is_full_trust:
            # Hard stops logged by an earlier run of this task were filed, or are void.
            (folder / GUARD_LOG_FILE_NAME).unlink(missing_ok=True)
        spine = spine_binary(search_path=search_path)
        command = settle_when_done(
            command=build_command(spec=spec, claude_binary=binary, spine=spine),
            spine=spine,
            run_file=runs.record_path(task_id=spec.task_id),
            confirm_seconds=self.confirm_seconds,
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
