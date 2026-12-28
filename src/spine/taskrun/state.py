"""What this machine's runner has started and not yet settled: one small file per task."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from ..paths import spine_home
from .constants import STATE_DIR_NAME

RUN_FILE_SUFFIX = ".run.json"


@dataclass(frozen=True, slots=True)
class Run:
    """One background process working on one task."""

    task_id: str
    phase: str
    pid: int
    session_id: str
    started_at: str
    cwd: str
    output_path: str
    error_path: str
    policy_path: str
    prompt_path: str
    worktree: str = ""
    branch: str = ""
    # A card nobody asked for: see FIELD_BACKLOG.
    is_backlog: bool = False


def state_dir() -> Path:
    return spine_home() / STATE_DIR_NAME


class RunStore:
    """Reads and writes the run files. One run per task at a time."""

    def __init__(self, *, directory: Path | None = None) -> None:
        self.directory = directory or state_dir()

    def _path(self, *, task_id: str) -> Path:
        return self.directory / f"{task_id}{RUN_FILE_SUFFIX}"

    def work_dir(self, *, task_id: str) -> Path:
        """Where a task's prompt, policy and output files go."""
        folder = self.directory / task_id
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def save(self, *, run: Run) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path(task_id=run.task_id).write_text(
            json.dumps(asdict(run), indent=2) + "\n", encoding="utf-8"
        )

    def get(self, *, task_id: str) -> Run | None:
        path = self._path(task_id=task_id)
        if not path.is_file():
            return None
        try:
            return Run(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError):
            return None

    def all(self) -> tuple[Run, ...]:
        if not self.directory.is_dir():
            return ()
        runs = []
        for path in sorted(self.directory.glob(f"*{RUN_FILE_SUFFIX}")):
            run = self.get(task_id=path.name.removesuffix(RUN_FILE_SUFFIX))
            if run is not None:
                runs.append(run)
        return tuple(runs)

    def remove(self, *, task_id: str) -> None:
        self._path(task_id=task_id).unlink(missing_ok=True)
