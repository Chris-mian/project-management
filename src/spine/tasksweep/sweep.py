"""One sweep: read recent transcripts, ask the model, add what it found as suggested tasks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..classify.client import ClassifierRefusedError
from ..constants import TASK_STEP_DROPPED, TASK_STEP_SUGGESTED
from ..task.model import Task, TaskSource
from ..task.store import TaskStore
from .constants import (
    MAX_CATCH_UP,
    MAX_EXISTING_TITLES,
    MAX_MESSAGES_PER_CALL,
    MAX_SESSIONS_PER_RUN,
    SWEEP_FIELD_SAID_AT,
    SWEEP_FIELD_SAID_IN,
    SWEEP_FIELD_SESSION,
)
from .finder import Want, WantFinder
from .memory import SweptMemory, sentence_fingerprint
from .transcripts import (
    SessionMessages,
    TypedMessage,
    has_privilege_stamp,
    read_session,
    transcript_files,
)


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A want the sweep found; `task_id` is empty on a dry run."""

    want: Want
    task_id: str = ""


@dataclass(slots=True)
class SweepOutcome:
    """What a run read, sent and added."""

    sessions_read: int = 0
    messages_sent: int = 0
    suggestions: list[Suggestion] = field(default_factory=list)
    refused_batches: int = 0


@dataclass(frozen=True, slots=True)
class KnownTasks:
    """Titles the model is told about, and request fingerprints checked locally."""

    titles: tuple[str, ...]
    request_fingerprints: frozenset[str]


def known_tasks(*, tasks: Sequence[Task]) -> KnownTasks:
    """Every task except dropped ones. Titles with a privilege stamp are left out."""
    kept = [task for task in tasks if task.step != TASK_STEP_DROPPED]
    titles = [task.title for task in kept if not has_privilege_stamp(text=task.title)]
    return KnownTasks(
        titles=tuple(titles[-MAX_EXISTING_TITLES:]),
        request_fingerprints=frozenset(
            sentence_fingerprint(sentence=task.request) for task in kept if task.request
        ),
    )


def _batches(*, messages: Sequence[TypedMessage]) -> tuple[tuple[TypedMessage, ...], ...]:
    return tuple(
        tuple(messages[start : start + MAX_MESSAGES_PER_CALL])
        for start in range(0, len(messages), MAX_MESSAGES_PER_CALL)
    )


def recent_sessions(*, root: Path, since: datetime) -> tuple[SessionMessages, ...]:
    """Sessions with typed messages since `since`, most recently touched last."""
    paths = transcript_files(root=root, since=since)
    sessions = (read_session(path=path, since=since) for path in paths)
    found = tuple(session for session in sessions if session is not None)
    return found[-MAX_SESSIONS_PER_RUN:]


def add_suggestion(*, store: TaskStore, want: Want) -> Task:
    """Write the want as a task with step suggested and source sweep, saying where it came
    from. The origin fields land in the same write and commit as the task."""
    message = want.message
    said_at = message.said_at.astimezone().isoformat(timespec="seconds")
    return store.add(
        title=want.title,
        request=want.sentence,
        source=str(TaskSource.SWEEP),
        step=TASK_STEP_SUGGESTED,
        extra={
            SWEEP_FIELD_SESSION: message.session_id,
            SWEEP_FIELD_SAID_AT: said_at,
            SWEEP_FIELD_SAID_IN: message.cwd,
        },
    )


@dataclass(slots=True)
class Sweeper:
    """Runs one sweep. With `dry_run` it writes no task and no memory."""

    finder: WantFinder
    store: TaskStore
    memory: SweptMemory
    dry_run: bool = False
    seen_this_run: set[str] = field(default_factory=set)

    def _is_new(self, *, want: Want, known: KnownTasks) -> bool:
        fingerprint = sentence_fingerprint(sentence=want.sentence)
        if fingerprint in self.seen_this_run or fingerprint in known.request_fingerprints:
            return False
        if self.memory.was_suggested(sentence=want.sentence):
            return False
        self.seen_this_run.add(fingerprint)
        return True

    def _record(self, *, want: Want) -> Suggestion:
        if self.dry_run:
            return Suggestion(want=want)
        task = add_suggestion(store=self.store, want=want)
        self.memory.mark_suggested(
            sentence=want.sentence, session_id=want.message.session_id, task_id=task.task_id
        )
        return Suggestion(want=want, task_id=task.task_id)

    def _sweep_batch(
        self,
        *,
        session: SessionMessages,
        batch: tuple[TypedMessage, ...],
        known: KnownTasks,
        outcome: SweepOutcome,
    ) -> None:
        outcome.messages_sent += len(batch)
        try:
            wants = self.finder.find(
                main_request=session.main_request, messages=batch, existing_titles=known.titles
            )
        except ClassifierRefusedError:
            outcome.refused_batches += 1
            wants = ()
        for want in wants:
            if self._is_new(want=want, known=known):
                outcome.suggestions.append(self._record(want=want))
        if not self.dry_run:
            self.memory.mark_swept(
                message_ids=(message.message_id for message in batch),
                session_id=session.session_id,
            )

    def cutoff(self, *, since: timedelta, now: datetime) -> datetime:
        """`now - since`, reaching back to the last successful run when that is earlier, so
        runs that failed in between lose nothing. Never further back than MAX_CATCH_UP."""
        cutoff = now - since
        last_success = self.memory.last_success()
        if last_success is not None and last_success < cutoff:
            cutoff = max(last_success, now - MAX_CATCH_UP)
        return cutoff

    def run(self, *, root: Path, since: timedelta, now: datetime | None = None) -> SweepOutcome:
        """Sweep sessions touched since `cutoff`. Model errors propagate, and only a run
        that finishes is recorded as the last success."""
        started = now or datetime.now(UTC)
        cutoff = self.cutoff(since=since, now=started)
        known = known_tasks(tasks=self.store.all())
        outcome = SweepOutcome()
        for session in recent_sessions(root=root, since=cutoff):
            outcome.sessions_read += 1
            pending = [
                message
                for message in session.messages
                if not self.memory.was_swept(message_id=message.message_id)
            ]
            for batch in _batches(messages=pending):
                self._sweep_batch(session=session, batch=batch, known=known, outcome=outcome)
        if not self.dry_run:
            self.memory.mark_success(at=started)
        return outcome
