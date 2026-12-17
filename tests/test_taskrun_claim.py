"""A run starts only once the pass that launched it has saved its run file.

These start real processes: a stand-in for the `claude` command that writes down each time it
is started, behind the real shell the launcher puts in front of every run.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from spine.guard.worker import PHASE_WORK, RunPolicy
from spine.taskrun.config import PhaseLimits
from spine.taskrun.launch import LaunchSpec, ProcessLauncher, shell_path
from spine.taskrun.state import RUN_FILE_SUFFIX, RunStore

FIRST_SESSION = "11111111-1111-1111-1111-111111111111"
SECOND_SESSION = "22222222-2222-2222-2222-222222222222"
CONFIRM_SECONDS = 1
EXIT_WAIT_SECONDS = 15.0
EXIT_POLL_SECONDS = 0.05
STARTS_LOG_ENV_VAR = "SPINE_TEST_STARTS_LOG"
FAKE_CLAUDE = (
    "#!/bin/sh\n"
    + "cat >/dev/null\n"
    + f'printf "%s\\n" "$*" >> "${STARTS_LOG_ENV_VAR}"\n'
    + "printf '{}\\n'\n"
)
FAKE_SPINE = "#!/bin/sh\nexit 0\n"


def _executable(*, path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def starts_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Put the stand-in commands first on PATH; yield the file each start is written to."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(path=bin_dir / "claude", text=FAKE_CLAUDE)
    _executable(path=bin_dir / "spine", text=FAKE_SPINE)
    log = tmp_path / "starts.log"
    log.touch()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.delenv("SHELL", raising=False)
    monkeypatch.setenv(STARTS_LOG_ENV_VAR, str(log))
    shell_path.cache_clear()
    yield log
    shell_path.cache_clear()


def _spec(*, cwd: Path, session_id: str) -> LaunchSpec:
    return LaunchSpec(
        task_id="T42",
        cwd=cwd,
        prompt="hello",
        schema={"type": "object"},
        limits=PhaseLimits(model="some-model", max_minutes=5, max_budget_usd=1.0),
        policy=RunPolicy(task_id="T42", phase=PHASE_WORK, cwd=cwd),
        session_id=session_id,
    )


def _wait_for_exit(*, pid: int) -> None:
    deadline = time.monotonic() + EXIT_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            finished, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if finished:
            return
        time.sleep(EXIT_POLL_SECONDS)
    raise AssertionError(f"process {pid} is still running")


def test_a_run_whose_pass_died_before_saving_it_never_starts(
    tmp_path: Path, starts_log: Path
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    runs = RunStore(directory=tmp_path / "state")
    launcher = ProcessLauncher(confirm_seconds=CONFIRM_SECONDS)

    orphan = launcher.start(
        spec=_spec(cwd=cwd, session_id=FIRST_SESSION), runs=runs, claude_binary="claude"
    )
    # The service restarts here: the pass is gone before it saves the run, so the next pass
    # finds no run for T42 and starts it again.
    assert runs.get(task_id="T42") is None
    second = launcher.start(
        spec=_spec(cwd=cwd, session_id=SECOND_SESSION), runs=runs, claude_binary="claude"
    )
    runs.save(run=second)
    _wait_for_exit(pid=second.pid)
    _wait_for_exit(pid=orphan.pid)

    starts = starts_log.read_text().splitlines()
    assert len(starts) == 1, starts
    assert SECOND_SESSION in starts[0]
    assert sorted(path.name for path in runs.directory.glob(f"*{RUN_FILE_SUFFIX}*")) == [
        f"T42{RUN_FILE_SUFFIX}"
    ], "the run file is written whole, with no partial file left beside it"


def test_a_run_that_is_never_saved_gives_up_without_starting(
    tmp_path: Path, starts_log: Path
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    runs = RunStore(directory=tmp_path / "state")
    launcher = ProcessLauncher(confirm_seconds=CONFIRM_SECONDS)

    began = time.monotonic()
    orphan = launcher.start(
        spec=_spec(cwd=cwd, session_id=FIRST_SESSION), runs=runs, claude_binary="claude"
    )
    _wait_for_exit(pid=orphan.pid)

    assert starts_log.read_text() == ""
    assert time.monotonic() - began < CONFIRM_SECONDS + EXIT_WAIT_SECONDS
    assert Path(orphan.output_path).read_text() == "", "it wrote nothing to the task's output"
