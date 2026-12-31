"""One pass of the runner: file what finished, then start what is waiting.

A pass is short and leaves the runs it starts going on their own, so it can be called every
minute and again whenever a task or message arrives.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from ..constants import (
    LEAD_TASK_SOURCE,
    TASK_CLOSED_STEPS,
    TASK_FEEDBACK_GENERAL_LINE,
    TASK_SECTION_FEEDBACK,
    TASK_SECTION_RESULT,
    TASK_STEP_CARD_READY,
    TASK_STEP_GO,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_NEEDS_YOU,
    TASK_STEP_SAVED,
    TASK_STEP_SUGGESTED,
    TASK_STEP_WORKING,
)
from ..guard.hardstops import TRUST_FULL, RepoRule
from ..guard.worker import PHASE_CARD, PHASE_WORK, RunPolicy, hard_stops_logged
from ..paths import claude_config_dir, task_cards_dir, tasks_dir, visible_files
from ..task import _apply_ask
from ..task.decision_briefs import open_required, owner_words
from ..task.messages import (
    AUTHOR_YOU,
    MESSAGES_READ_FIELD,
    messages,
    owner_message_count,
    unread,
)
from ..task.model import Task, now_stamp
from ..task.store import SessionTasks, TaskNotFoundError, TaskStore, machine_name
from ..task.sync import sync
from ..taskboard.board import parse_stamp
from ..tasksweep.constants import DEFAULT_CLAUDE_PROJECTS_DIR
from .api import (
    go_stamp,
    has_new_claim,
    is_backlog_card,
    is_card_run_unwanted,
    is_runner_carried,
)
from .autonomy import is_rule_started, rule_resume_refusal, rule_start_refusal
from .closing import (
    close_refusal,
    closed_by_rule,
    is_objected,
    owner_disposition,
    reopened,
    with_owner_disposition,
)
from .config import RepoConfig, RunnerConfig, config_path
from .constants import (
    BACKLOG_QUIET_HOURS,
    BACKLOG_YES,
    CODE_KIND,
    DEFAULT_SANDBOX_READ,
    FIELD_BACKLOG,
    FIELD_CLAIM,
    FIELD_CLAIM_SEEN,
    FIELD_GO_CARD,
    FIELD_GRANTED_BY,
    FIELD_GRANTED_CARD,
    FIELD_GRANTED_SEEN,
    FIELD_MACHINE,
    FIELD_READ_BEFORE,
    FIELD_REPO,
    FIELD_RULE_WAIT,
    FIELD_RUN,
    FIELD_SEEN_AT,
    FIELD_SEEN_GO,
    FIELD_SESSION,
    FIELD_START_FAILED_AT,
    FIELD_STARTED,
    FIELD_STATE,
    FIELD_WAIT,
    GO_BY_SESSION,
    GRANTED_BY_RULE,
    HANDED_OVER_SOURCES,
    HELD_FILE_NAME,
    HELD_TIP_KEY,
    OUTCOME_DONE,
    REOPENED_BY_REPLY_EVENT,
    RESULTS_DIR_NAME,
    RULE_PROOF_FAILED,
    RUN_BACKGROUND,
    STATE_PREPARING,
    STATE_WORKING,
    TICK_AGAIN_FILE_NAME,
    TICK_LOCK_DIR_NAME,
    WAIT_GUARD,
    WAIT_NO_SLOT,
)
from .launch import (
    GUARD_LOG_FILE_NAME,
    POLICY_FILE_NAME,
    Launcher,
    LaunchError,
    LaunchSpec,
    Sandbox,
)
from .prompts import CARD_SCHEMA, WORK_SCHEMA, card_prompt, resume_prompt, work_prompt
from .publish import Published, Publisher, PublishRequest, branch_tip
from .results import (
    HARD_STOP_QUESTION,
    RunOutput,
    has_failed_card,
    has_leftovers,
    read_output,
    settle_card,
    settle_failure,
    settle_leftovers,
    settle_work,
)
from .state import Run, RunStore
from .worktree import (
    WorktreeError,
    ensure_worktree,
    git_internals,
    included_settings_files,
    settings_paths,
)

LOCK_PID_FILE_NAME = "pid"
TRANSCRIPT_SUFFIX = ".jsonl"
RUN_GONE_DETAIL = "the run is no longer on this machine (it may have restarted)."
OVERDUE_DETAIL = "it ran past its {minutes}-minute limit and was stopped."
# Rounds one pass may go through when other passes keep asking it to go again.
MAX_ROUNDS_PER_PASS = 5
STEPS_BEFORE_GO = (TASK_STEP_SAVED, TASK_STEP_CARD_READY)
STEPS_AFTER_GO = (TASK_STEP_WORKING, TASK_STEP_NEEDS_YOU, TASK_STEP_IN_REVIEW)
PR_BODY_FILE_NAME = "pull-request-body.md"
CARD_CWD_NAME = "card"
PUSH_WORD = "push"
HELD_NOTE = (
    "Not pushed: this repository's settings hold every push for your word. Reply `push` on "
    "this task to push branch `{branch}` as it stands now, at commit {tip}, and open the "
    "draft pull request."
)
NOTHING_HELD = "no commit was on record as held for this task."
SHORT_HASH_CHARS = 12
NOTHING_TO_PUSH = "Nothing was pushed: the branch has no new commits."
PUBLISH_FAILED = "The branch was not pushed: {reason}"
REMOTE_PREFIX = "origin/"
GO_OUTDATED_EVENT = "the go was for another card, so it is asked for again"
NAME_PATTERN = re.compile(r"[\w.-]+")
# A web or ssh address of a repository: host, owner, then the name.
ADDRESS_PATTERN = re.compile(r"(?:\w+://[^/]+/|[\w.-]+@[\w.-]+:)[^/]+/(?P<name>[^/)>\]\"'`,;!?#]+)")
WORD_BREAK = re.compile(r"[\s,;|]+")
WORD_EDGES = ".,;:!?()[]{}<>\"'`*/"


def read_roots(*, config: RunnerConfig) -> tuple[str, ...]:
    """Under the home folder, what every run's shell may read: the tools tests run, the
    repositories and documents, the ledger, and git's own settings."""
    places = [
        *DEFAULT_SANDBOX_READ,
        *config.sandbox_read,
        *included_settings_files(),
        str(claude_config_dir()),
        str(tasks_dir()),
        *(str(repo.path) for repo in config.repos),
    ]
    if config.default_cwd is not None:
        places.append(str(config.default_cwd))
    return tuple(place for place in places if Path(place).expanduser().exists())


@dataclass(frozen=True, slots=True)
class Plan:
    """What the runner should start for one task."""

    task: Task
    phase: str
    messages: tuple[str, ...] = ()
    is_resume: bool = False
    # A card for a task nobody handed over: it starts last and does not wait on Chris.
    is_backlog: bool = False
    # Work the autonomy rule starts or resumes with no go on file. It always runs sandboxed.
    by_rule: bool = False


@dataclass(slots=True)
class TickReport:
    """What one pass did, a line each."""

    lines: list[str] = field(default_factory=list)

    def note(self, *, text: str) -> None:
        self.lines.append(text)


def _is_backlog(*, task: Task, has_session: bool) -> bool:
    """Whether nobody handed this uncarded task to the runner: a session has or had it, or it
    came from an old list. A message from Chris hands over one no session has had; on the
    others it may be meant for the session."""
    if is_runner_carried(task=task):
        return False
    if has_session or task.owner or has_new_claim(task=task):
        return True
    return task.source not in HANDED_OVER_SOURCES and not unread(task=task)


def _is_card_due(*, task: Task, config: RunnerConfig, has_session: bool, now: datetime) -> bool:
    """Whether an uncarded saved task should get its card now. All of them do; a backlog task
    waits until nothing has touched it for a while, as a session may be writing its card."""
    since = parse_stamp(text=config.since)
    if since is not None and now < since:
        return False
    if not _is_backlog(task=task, has_session=has_session):
        return True
    touched = parse_stamp(text=task.updated_at)
    return touched is not None and now - touched >= timedelta(hours=BACKLOG_QUIET_HOURS)


def _is_failed_backlog_card(*, task: Task) -> bool:
    """Whether a backlog card waits on the owner: it failed, or its run hit a hard stop."""
    return is_backlog_card(task=task) and task.step == TASK_STEP_NEEDS_YOU and not task.go_by


def _is_go_outdated(*, task: Task) -> bool:
    """Whether work is due for the first time, on another card than the go was given for."""
    approved = task.field(key=FIELD_GO_CARD)
    if approved in ("", task.card_mark) or task.field(key=FIELD_SESSION):
        return False
    if task.step == TASK_STEP_GO:
        # A session that wrote the other card after the go has the task, and it still needs one.
        return not task.go_by.startswith(GO_BY_SESSION)
    is_asked = task.step in STEPS_AFTER_GO and bool(unread(task=task))
    return is_asked and is_runner_carried(task=task)


def _names_in(*, text: str, known: set[str]) -> set[str]:
    """What a text names as a repository, in lower case: every known name that stands on its own,
    and the repository of every address, known or not. The rest of an address names nothing."""
    names: set[str] = set()
    for word in WORD_BREAK.split(text.lower()):
        if "/" not in word:
            names |= {part.strip(".") for part in NAME_PATTERN.findall(word)} & known
            continue
        address = ADDRESS_PATTERN.search(word)
        if address is not None:
            names.add(address["name"].rstrip(".").removesuffix(".git"))
            continue
        # `owner/name`, or two names with a slash between them.
        owner, _, name = word.strip(WORD_EDGES).partition("/")
        name = name.removesuffix(".git")
        if name in known:
            names |= {name} | ({owner} & known)
    return names


def _repo_named_in(*, texts: tuple[str, ...], config: RunnerConfig) -> str:
    """The repository the latest text to name any names, or empty when it names several or one
    this runner does not know. An answer counts by its own words, not the question it quotes."""
    keys = {repo.key.lower(): repo.key for repo in config.repos}
    for text in reversed(texts):
        names = _names_in(text=owner_words(text=text), known=set(keys))
        if names:
            return keys.get(names.pop(), "") if len(names) == 1 else ""
    return ""


def _failed_at(*, task: Task) -> int:
    """`start_failed_at` as a number; 0 when missing or unreadable."""
    try:
        return max(0, int(task.field(key=FIELD_START_FAILED_AT)))
    except ValueError:
        return 0


def plan_for(*, task: Task, config: RunnerConfig, has_session: bool, now: datetime) -> Plan | None:
    """What to start for this task now, or None."""
    if task.step in TASK_CLOSED_STEPS or task.step == TASK_STEP_SUGGESTED:
        return None
    pending = tuple(message.text for message in unread(task=task))
    has_new_reply = bool(pending) and owner_message_count(task=task) > _failed_at(task=task)
    ours = is_runner_carried(task=task)
    if (
        task.step == TASK_STEP_NEEDS_YOU
        and has_new_reply
        and not has_leftovers(task=task)
        and (
            (ours and not (task.has_card and (task.go_by or is_rule_started(task=task))))
            or (has_failed_card(task=task) and not task.go_by)
        )
    ):
        # A reply before go has the card written again, whatever the runner asked; one about a
        # failed card does so whoever has the task. Earlier tries were given the earlier
        # messages, so this one gets them all again.
        return Plan(
            task=task,
            phase=PHASE_CARD,
            messages=tuple(
                message.text for message in messages(task=task) if message.author == AUTHOR_YOU
            ),
            is_backlog=_is_failed_backlog_card(task=task),
        )
    if not task.has_card:
        if (
            task.step == TASK_STEP_SAVED
            and not task.go_by.startswith(GO_BY_SESSION)
            and (ours or _is_card_due(task=task, config=config, has_session=has_session, now=now))
        ):
            return Plan(
                task=task,
                phase=PHASE_CARD,
                messages=pending,
                is_backlog=_is_backlog(task=task, has_session=has_session),
            )
        return None
    if not ours:
        return None
    return _carded_plan(
        task=task,
        config=config,
        pending=pending,
        has_new_reply=has_new_reply,
        has_session=has_session,
        now=now,
    )


def _carded_plan(
    *,
    task: Task,
    config: RunnerConfig,
    pending: tuple[str, ...],
    has_new_reply: bool,
    has_session: bool,
    now: datetime,
) -> Plan | None:
    """What to start for a carded task the runner carries: a new card, or its work."""
    if task.step in STEPS_BEFORE_GO:
        if has_new_reply:
            return Plan(task=task, phase=PHASE_CARD, messages=pending)
        refusal = rule_start_refusal(
            task=task, autonomy=config.autonomy, has_session=has_session, now=now
        )
        return None if refusal else Plan(task=task, phase=PHASE_WORK, by_rule=True)
    by_rule = not task.go_by
    if by_rule and rule_resume_refusal(task=task, autonomy=config.autonomy, now=now):
        # Work never starts without a go on file or a rule that still covers it.
        return None
    if _is_go_outdated(task=task):
        return None
    if open_required(task=task):
        # Go may have been given on another machine before a required question reached it.
        return None
    if task.step == TASK_STEP_GO:
        return Plan(task=task, phase=PHASE_WORK, messages=pending, by_rule=by_rule)
    if task.step in STEPS_AFTER_GO and has_new_reply:
        return Plan(
            task=task, phase=PHASE_WORK, messages=pending, is_resume=True, by_rule=by_rule
        )
    return None


def _process_exists(*, pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def tick_lock(*, directory: Path) -> Iterator[bool]:
    """Yield True when this pass holds the lock, False when another live pass does.

    The lock names its holder's pid, so one left by a pass that died is taken over; a pass
    that is only slow (creating a worktree) keeps it.
    """
    lock_dir = directory / TICK_LOCK_DIR_NAME
    pid_file = lock_dir / LOCK_PID_FILE_NAME
    directory.mkdir(parents=True, exist_ok=True)
    for _attempt in range(2):
        try:
            lock_dir.mkdir()
        except FileExistsError:
            try:
                holder = int(pid_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                holder = 0
            if holder and _process_exists(pid=holder):
                yield False
                return
            shutil.rmtree(lock_dir, ignore_errors=True)
            continue
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield True
        finally:
            shutil.rmtree(lock_dir, ignore_errors=True)
        return
    yield False


class Runner:
    """Settles finished runs and starts new ones, within the settings' limits."""

    def __init__(
        self,
        *,
        config: RunnerConfig,
        store: TaskStore,
        runs: RunStore,
        launcher: Launcher,
        sessions: SessionTasks | None = None,
        now: datetime | None = None,
        projects_dir: Path | None = None,
        guard_check: Callable[[], str] | None = None,
        publisher: Publisher | None = None,
        rule_check: Callable[[], str] | None = None,
        fresh_config: Callable[[], RunnerConfig | None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.runs = runs
        self.launcher = launcher
        self.sessions = sessions or SessionTasks()
        self.now = now or datetime.now().astimezone()
        self.projects_dir = projects_dir or Path(DEFAULT_CLAUDE_PROJECTS_DIR).expanduser()
        # Returns why no run may start, or empty. Asked once a pass, only when one would start.
        self.guard_check = guard_check
        self._guard_problem: str | None = None
        # Pushes a finished run's branch and opens its draft pull request. None: nothing is.
        self.publisher = publisher
        self._read_roots: tuple[str, ...] | None = None
        # Returns why a sandboxed run cannot be proven here, or empty. Rule starts need it.
        self.rule_check = rule_check
        self._rule_problem: str | None = None
        # The settings and time as they are at launch, read again for a start by rule.
        self.fresh_config = fresh_config or (lambda: self.config)
        self.clock = clock or (lambda: self.now)

    @property
    def read_roots(self) -> tuple[str, ...]:
        if self._read_roots is None:
            self._read_roots = read_roots(config=self.config)
        return self._read_roots

    def tick(self) -> TickReport:
        """Settle finished runs and start waiting ones.

        A pass that finds another one going leaves a note asking it to go round once more, so a
        message or a finished run is never left for the next minute's pass. While nothing is
        waiting the guard check is brought up to date, so a new command line version is tested
        before a message arrives rather than after.
        """
        report = TickReport()
        again = self.runs.directory / TICK_AGAIN_FILE_NAME
        self.runs.directory.mkdir(parents=True, exist_ok=True)
        again.touch()
        with tick_lock(directory=self.runs.directory) as is_held:
            if not is_held:
                report.note(text="another pass is running")
                return report
            for _round in range(MAX_ROUNDS_PER_PASS):
                again.unlink(missing_ok=True)
                self._settle_finished(report=report)
                self._recover_lost(report=report)
                self._hand_over_leftovers(report=report)
                self._ask_go_again(report=report)
                self._reopen_objected(report=report)
                self._hand_out_plans(report=report)
                self._close_quiet(report=report)
                self._start_waiting(report=report)
                self._warm_guard()
                if not again.exists():
                    break
        return report

    def _warm_guard(self) -> None:
        """Run the guard check now, once per pass, so a run never waits on it later."""
        if self.guard_check is not None and self._guard_problem is None:
            self._guard_problem = self.guard_check()

    # --- settle ------------------------------------------------------------------------

    def _limit_minutes(self, *, run: Run) -> int:
        limits = self.config.card if run.phase == PHASE_CARD else self.config.work
        return limits.max_minutes

    def _is_overdue(self, *, run: Run) -> bool:
        started = parse_stamp(text=run.started_at)
        if started is None:
            return False
        return self.now - started > timedelta(minutes=self._limit_minutes(run=run))

    def _settle_finished(self, *, report: TickReport) -> None:
        for run in self.runs.all():
            if self.launcher.is_alive(run=run):
                if not self._is_overdue(run=run):
                    continue
                self.launcher.stop(run=run)
                detail = OVERDUE_DETAIL.format(minutes=self._limit_minutes(run=run))
                self._fail(
                    task_id=run.task_id,
                    is_card=run.phase == PHASE_CARD,
                    detail=detail,
                )
                report.note(text=f"{run.task_id}: stopped, {detail}")
            else:
                self._settle(run=run, report=report)
            self.runs.remove(task_id=run.task_id)

    def _request(
        self, *, task: Task, branch: str, title: str, body: str, open_pr: bool, tip: str = ""
    ) -> PublishRequest | None:
        repo = self.config.repo(key=task.field(key=FIELD_REPO))
        if repo is None or not branch:
            return None
        return PublishRequest(
            repo=repo.path,
            branch=branch,
            base=repo.base,
            title=" ".join(title.split()) or task.title,
            body=body,
            body_path=self.runs.work_dir(task_id=task.task_id) / PR_BODY_FILE_NAME,
            open_pr=open_pr,
            remote=repo.remote,
            tip=tip,
        )

    def _published(self, *, request: PublishRequest) -> Published:
        """The push's outcome. Whatever goes wrong becomes a line on the task, not a crash
        that would stop every later pass."""
        if self.publisher is None:
            return Published()
        try:
            return self.publisher(request)
        except Exception as problem:  # noqa: BLE001
            return Published(note=PUBLISH_FAILED.format(reason=problem))

    def _holds_push(self, *, repo: RepoConfig | None) -> bool:
        """Whether this repository's commits wait for a reply of `push`. Under full trust a run
        pushes its own branch itself, so nothing is held."""
        return repo is not None and repo.hold_push and not self.config.is_full_trust

    def _held_path(self, *, task_id: str) -> Path:
        return self.runs.work_dir(task_id=task_id) / HELD_FILE_NAME

    def _publish(self, *, run: Run, output: RunOutput) -> RunOutput:
        """Push what a code run committed, and put the outcome into what gets filed."""
        task = self.store.get(task_id=run.task_id)
        if self.publisher is None or task is None or not run.worktree:
            return output
        structured = output.structured
        title = structured.get("pr_title") if isinstance(structured.get("pr_title"), str) else ""
        body = structured.get("pr_body") if isinstance(structured.get("pr_body"), str) else ""
        request = self._request(
            task=task,
            branch=run.branch,
            title=title,
            body=body,
            open_pr=output.is_ok and structured.get("outcome") == OUTCOME_DONE,
        )
        if request is None:
            return output
        repo = self.config.repo(key=task.field(key=FIELD_REPO))
        if self._holds_push(repo=repo):
            # The commit is written down now, so a later `push` sends this and nothing newer.
            tip = branch_tip(request)
            held = {"title": request.title, "body": request.body, HELD_TIP_KEY: tip}
            self._held_path(task_id=task.task_id).write_text(
                json.dumps(held, ensure_ascii=True), encoding="utf-8"
            )
            shown = tip[:SHORT_HASH_CHARS] or "none"
            published = Published(note=HELD_NOTE.format(branch=run.branch, tip=shown))
        else:
            published = self._published(request=request)
        return _with_published(output=output, published=published)

    def _push_on_request(self, *, task: Task, report: TickReport) -> bool:
        """A reply of just `push` pushes the task's branch, with no new run."""
        pending = unread(task=task)
        is_asked = bool(pending) and all(
            message.text.strip().lower() == PUSH_WORD for message in pending
        )
        if self.publisher is None or not is_asked or task.step not in STEPS_AFTER_GO:
            return False
        held = _read_held(path=self._held_path(task_id=task.task_id))
        request = self._request(
            task=task,
            branch=task.branch,
            title=held.get("title", ""),
            body=held.get("body", ""),
            open_pr=True,
            tip=held.get(HELD_TIP_KEY, ""),
        )
        if request is None:
            return False
        repo = self.config.repo(key=task.field(key=FIELD_REPO))
        if self._holds_push(repo=repo) and not request.tip:
            published = Published(note=PUBLISH_FAILED.format(reason=NOTHING_HELD))
        else:
            published = self._published(request=request)
        if published.is_pushed:
            self._held_path(task_id=task.task_id).unlink(missing_ok=True)
        self.store.edit(
            task_id=task.task_id,
            message="pushed on request",
            change=lambda current: _with_push(task=current, published=published),
        )
        report.note(text=f"{task.task_id}: pushed on request")
        return True

    def _settle(self, *, run: Run, report: TickReport) -> None:
        output = read_output(run=run)
        if run.phase == PHASE_WORK:
            output = self._publish(run=run, output=output)
        try:
            if run.phase == PHASE_CARD:
                task = settle_card(
                    store=self.store,
                    task_id=run.task_id,
                    output=output,
                )
            else:
                task = settle_work(store=self.store, task_id=run.task_id, output=output)
        except TaskNotFoundError:
            report.note(text=f"{run.task_id}: its task file is gone; result dropped")
            return
        is_card = run.phase == PHASE_CARD
        asked = self._ask_about_hard_stops(
            task_id=run.task_id, is_card=is_card, is_backlog_run=run.is_backlog
        )
        task = asked or task
        self._sync_results(task_id=run.task_id)
        report.note(text=f"{run.task_id}: {run.phase} run filed, now {task.step}")

    def _ask_about_hard_stops(
        self, *, task_id: str, is_card: bool, is_backlog_run: bool = False
    ) -> Task | None:
        """Under full trust, each hard stop a run hit becomes a question for the owner, so the
        task waits whatever the run itself reported. The log is cleared once that is filed. A
        card run a session took the task from asks nothing, and a backlog card that hit one still
        holds back the rest."""
        if not self.config.is_full_trust:
            return None
        log_path = self.runs.work_dir(task_id=task_id) / GUARD_LOG_FILE_NAME
        stopped = hard_stops_logged(log_path=log_path)
        if not stopped:
            log_path.unlink(missing_ok=True)
            return None

        def change(current: Task) -> Task:
            if current.step in TASK_CLOSED_STEPS:
                return current.with_log_entry(event="hard stops arrived after the task closed")
            if is_card and is_card_run_unwanted(task=current):
                return current.with_log_entry(event="hard stops of a dropped card run")
            for what in stopped:
                current = _apply_ask(task=current, question=HARD_STOP_QUESTION.format(what=what))
            if is_backlog_run:
                current = current.with_fields(fields={FIELD_BACKLOG: BACKLOG_YES})
            return current.with_log_entry(event=f"background run hit {len(stopped)} hard stop(s)")

        try:
            task = self.store.edit(task_id=task_id, message="hard stop", change=change)
        except TaskNotFoundError:
            return None
        log_path.unlink(missing_ok=True)
        return task

    def _fail(
        self,
        *,
        task_id: str,
        is_card: bool,
        detail: str,
        fields: dict[str, object] | None = None,
    ) -> None:
        """Say on the task why its run ended without a result, and ask about any hard stops
        it hit first (a run stopped for running too long may have)."""
        try:
            settle_failure(
                store=self.store,
                task_id=task_id,
                is_card=is_card,
                detail=detail,
                fields=fields,
            )
        except TaskNotFoundError:
            return
        self._ask_about_hard_stops(task_id=task_id, is_card=is_card)

    def _recover_lost(self, *, report: TickReport) -> None:
        """A task marked as running here with no run on file would otherwise wait forever."""
        known = {run.task_id for run in self.runs.all()}
        for task in self.store.open_tasks():
            state = task.field(key=FIELD_STATE)
            if state not in (STATE_PREPARING, STATE_WORKING) or task.task_id in known:
                continue
            if task.field(key=FIELD_MACHINE) != machine_name():
                continue
            self._fail(
                task_id=task.task_id, is_card=state == STATE_PREPARING, detail=RUN_GONE_DETAIL
            )
            report.note(text=f"{task.task_id}: {RUN_GONE_DETAIL}")

    def _hand_over_leftovers(self, *, report: TickReport) -> None:
        for task in self.store.open_tasks():
            if has_leftovers(task=task):
                settle_leftovers(store=self.store, task_id=task.task_id)
                report.note(text=f"{task.task_id}: a session has it, card run closed")

    def _ask_go_again(self, *, report: TickReport) -> None:
        """A go given for another card than the one now on file is asked for again."""

        def change(task: Task) -> Task:
            if not _is_go_outdated(task=task):
                return task
            fields = {"step": TASK_STEP_CARD_READY, "go_by": "", FIELD_GO_CARD: ""}
            return task.with_fields(fields=fields).with_log_entry(event=GO_OUTDATED_EVENT)

        for task in self.store.open_tasks():
            if _is_go_outdated(task=task):
                self.store.edit(task_id=task.task_id, message=GO_OUTDATED_EVENT, change=change)
                report.note(text=f"{task.task_id}: {GO_OUTDATED_EVENT}")

    def _hand_out_plans(self, *, report: TickReport) -> None:
        """Hand out the ready tasks of every approved lead plan. One plan that cannot be handed
        out is reported and the pass goes on."""
        from ..lead.handout import advance_plan, approved_plans

        for path in approved_plans():
            try:
                result = advance_plan(path=path, store=self.store)
            except Exception as problem:  # noqa: BLE001
                report.note(text=f"{path.name}: not handed out: {problem}")
                continue
            for task_id in result.created:
                report.note(text=f"{path.name}: handed out {task_id}")

    def _reopen_objected(self, *, report: TickReport) -> None:
        """A task the rule closed goes back to review when anything came after the close, and
        keeps the owner's own Done or Drop where a merge brought one in."""
        for task in self.store.all():
            if owner_disposition(task=task):
                self._edit_quietly(
                    task_id=task.task_id,
                    message="owner's own close kept",
                    change=lambda current: with_owner_disposition(task=current)
                    if owner_disposition(task=current)
                    else current,
                    report=report,
                )
                continue
            if not is_objected(task=task):
                continue
            self._edit_quietly(
                task_id=task.task_id,
                message=REOPENED_BY_REPLY_EVENT,
                change=lambda current: reopened(task=current)
                if is_objected(task=current)
                else current,
                report=report,
            )
            report.note(text=f"{task.task_id}: {REOPENED_BY_REPLY_EVENT}")

    def _close_quiet(self, *, report: TickReport) -> None:
        """Close each result the rule's own work produced once it has been quiet long enough.
        Checked again on the task as it is under its lock."""
        autonomy, rule = self.config.autonomy, self.config.autonomy.rule
        if rule is None:
            return
        for task in self.store.open_tasks():
            if self.sessions.sessions_for(task_id=task.task_id):
                # A live session has the task, as it would hold back a start by rule.
                continue
            if close_refusal(task=task, autonomy=autonomy, now=self.clock()):
                continue

            def change(current: Task) -> Task:
                # The settings on disk now: the rule may have been removed during the pass.
                fresh = self._settings_now()
                if fresh is None or not fresh.is_enabled_here or fresh.autonomy.rule is None:
                    return current
                if self.sessions.sessions_for(task_id=current.task_id):
                    return current
                if close_refusal(task=current, autonomy=fresh.autonomy, now=self.clock()):
                    return current
                return closed_by_rule(task=current, days=fresh.autonomy.rule.close_after_days)

            if self._edit_quietly(
                task_id=task.task_id, message="closed by rule", change=change, report=report
            ):
                report.note(text=f"{task.task_id}: closed by rule")

    def _edit_quietly(
        self, *, task_id: str, message: str, change: Callable[[Task], Task], report: TickReport
    ) -> bool:
        """One task edit whose failure is reported and does not stop the pass."""
        try:
            self.store.edit(task_id=task_id, message=message, change=change)
        except Exception as problem:  # noqa: BLE001
            report.note(text=f"{task_id}: {message} not saved: {problem}")
            return False
        return True

    def _results_dir(self, *, task_id: str) -> Path:
        return tasks_dir() / RESULTS_DIR_NAME / task_id

    def _sync_results(self, *, task_id: str) -> None:
        files = visible_files(folder=self._results_dir(task_id=task_id))
        if files:
            sync(paths=files, message=f"task {task_id}: results", wait_seconds=0)

    # --- start -------------------------------------------------------------------------

    def _start_waiting(self, *, report: TickReport) -> None:
        running = {run.task_id for run in self.runs.all()}
        room = self.config.max_parallel - len(running)
        if room <= 0:
            waiting = self._work_plans(running=running)
            self._note_waiting(plans=waiting, reason=WAIT_NO_SLOT, report=report)
            return
        queue = self._start_queue(running=running, report=report)
        for position, plan in enumerate(queue):
            reason = WAIT_NO_SLOT if room <= 0 else ""
            if not reason and not self._guard_holds(report=report):
                reason = WAIT_GUARD
            if reason:
                self._note_waiting(plans=queue[position:], reason=reason, report=report)
                return
            if self._start(plan=plan, report=report):
                room -= 1

    def _work_plans(self, *, running: set[str]) -> list[Plan]:
        """The work that would start now if a slot were free."""
        plans: list[Plan] = []
        for task in self.store.open_tasks():
            if task.task_id in running:
                continue
            has_session = bool(self.sessions.sessions_for(task_id=task.task_id))
            plan = plan_for(task=task, config=self.config, has_session=has_session, now=self.now)
            if plan is not None and plan.phase == PHASE_WORK:
                plans.append(plan)
        return plans

    def _note_waiting(self, *, plans: Sequence[Plan], reason: str, report: TickReport) -> None:
        """Say on each task whose work cannot start this pass that its go was seen and why it
        waits, once per go and reason, so its owner is not left guessing whether it was."""
        for plan in plans:
            if plan.phase != PHASE_WORK or not _owes_receipt(task=plan.task, reason=reason):
                continue
            # Read again: a task closed, dropped or given a new go since the scan owes nothing.
            current = self.store.get(task_id=plan.task.task_id)
            if current is None or current.go_by != plan.task.go_by:
                continue
            if current.step != TASK_STEP_GO or not _owes_receipt(task=current, reason=reason):
                continue
            try:
                self.store.edit(
                    task_id=current.task_id,
                    message="go seen, not started yet",
                    change=lambda task, seen_go=current.go_by: _with_waiting_receipt(
                        task=task, seen_go=seen_go, reason=reason
                    ),
                )
            except TaskNotFoundError:
                continue
            report.note(text=f"{current.task_id}: go seen, waiting: {reason}")

    def _start_queue(self, *, running: set[str], report: TickReport) -> list[Plan]:
        """What would start now, in the order it starts."""
        open_tasks = self.store.open_tasks()
        plans: list[Plan] = []
        for task in open_tasks:
            if task.task_id in running or self._push_on_request(task=task, report=report):
                continue
            has_session = bool(self.sessions.sessions_for(task_id=task.task_id))
            plan = plan_for(task=task, config=self.config, has_session=has_session, now=self.now)
            if plan is not None:
                plans.append(plan)
        # What Chris handed over goes first. Backlog cards are written one at a time and a failed
        # one holds back the rest, so an outage asks him one question and not one per task.
        failed = [plan for plan in plans if _is_failed_backlog_card(task=plan.task)]
        backlog = [plan for plan in plans if plan.is_backlog and plan not in failed][:1]
        if any(run.is_backlog for run in self.runs.all()) or any(
            _is_failed_backlog_card(task=task) for task in open_tasks
        ):
            backlog = []
        return [*(plan for plan in plans if not plan.is_backlog), *failed, *backlog]

    def _guard_holds(self, *, report: TickReport) -> bool:
        """Whether runs may start: the guard has been shown to stop a run from writing."""
        if self.guard_check is None:
            return True
        if self._guard_problem is None:
            self._guard_problem = self.guard_check()
            if self._guard_problem:
                report.note(text=f"nothing started, the guard check failed: {self._guard_problem}")
        return not self._guard_problem

    def _rule_proof(self) -> str:
        """Why a sandboxed run cannot be proven on this machine, or empty. Asked once a pass."""
        if self.rule_check is None:
            return ""
        if self._rule_problem is None:
            try:
                self._rule_problem = self.rule_check()
            except Exception as problem:  # noqa: BLE001
                # A check that cannot run proves nothing; other work goes on.
                self._rule_problem = f"the check could not run: {problem}"
        return self._rule_problem

    def _note_rule_wait(self, *, task_id: str, reason: str) -> None:
        """Say on the task why the rule did not start it, once per reason."""

        def change(task: Task) -> Task:
            if task.field(key=FIELD_RULE_WAIT) == reason:
                return task
            return task.with_fields(fields={FIELD_RULE_WAIT: reason}).with_log_entry(
                event=f"not started by rule: {reason}"
            )

        self.store.edit(task_id=task_id, message="not started by rule", change=change)

    def _held_for_proof(self, *, plan: Plan, report: TickReport) -> bool:
        """Whether sandboxed work waits because the sandbox is not proven here; says why."""
        if not _is_sandboxed(plan=plan) or not self._rule_proof():
            return False
        task_id = plan.task.task_id
        reason = f"{RULE_PROOF_FAILED}: {self._rule_proof()}"
        try:
            self._note_rule_wait(task_id=task_id, reason=reason)
        except Exception as problem:  # noqa: BLE001
            report.note(text=f"{task_id}: could not record why it waits: {problem}")
        report.note(text=f"{task_id}: not started by rule, {reason}")
        return True

    def _recorded_grant(self, *, plan: Plan, report: TickReport) -> bool:
        """Put the rule's start on the task before the run exists, so its card stays sandboxed
        whatever happens next. The rule is checked once more inside that same locked edit, with
        the settings and time as they are then. False, and nothing starts, when it no longer
        allows the start or the start cannot be written."""
        allowed: list[bool] = []

        def change(task: Task) -> Task:
            if not self._still_allowed(task=task, plan=plan):
                return task
            allowed.append(True)
            return task.with_fields(fields=_granted(task=task, started_at=now_stamp()))

        task_id = plan.task.task_id
        try:
            self.store.edit(task_id=task_id, message="started by rule", change=change)
        except Exception as problem:  # noqa: BLE001
            report.note(text=f"{task_id}: not started, the rule's start not saved: {problem}")
            return False
        if not allowed:
            report.note(text=f"{task_id}: the rule no longer allows it, not started")
        return bool(allowed)

    def _still_allowed(self, *, task: Task, plan: Plan) -> bool:
        """Whether the task as it is now, the settings on disk and the time now still start
        this same run by rule."""
        config = self._settings_now()
        if config is None or not config.is_enabled_here:
            return False
        has_session = bool(self.sessions.sessions_for(task_id=task.task_id))
        current = plan_for(task=task, config=config, has_session=has_session, now=self.clock())
        return (
            current is not None
            and current.by_rule
            and current.phase == plan.phase
            and current.messages == plan.messages
            and current.task.card == plan.task.card
        )

    def _failed_start(self, *, plan: Plan, problem: Exception, report: TickReport) -> None:
        """Say on the task that its run could not start. Remember how many replies this try had:
        only a later reply asks for another try, and every unread reply goes to the next run."""
        task_id = plan.task.task_id
        report.note(text=f"{task_id}: could not start: {problem}")
        try:
            self._fail(
                task_id=task_id,
                is_card=plan.phase == PHASE_CARD,
                detail=str(problem),
                fields={
                    FIELD_START_FAILED_AT: str(owner_message_count(task=plan.task)),
                    FIELD_BACKLOG: BACKLOG_YES if plan.is_backlog else "",
                    FIELD_CLAIM_SEEN: plan.task.field(key=FIELD_CLAIM),
                },
            )
        except Exception as failure:  # noqa: BLE001
            # The rest of the pass still runs; the next pass tries this task again.
            report.note(text=f"{task_id}: could not record the failure: {failure}")

    def _start(self, *, plan: Plan, report: TickReport) -> bool:
        task_id = plan.task.task_id
        is_card = plan.phase == PHASE_CARD
        if self._held_for_proof(plan=plan, report=report):
            return False
        plan = plan if is_card else self._with_repo(plan=plan)
        try:
            spec = self._card_spec(plan=plan) if is_card else self._work_spec(plan=plan)
            if not self._is_still_planned(plan=plan):
                report.note(text=f"{task_id}: changed while its run was made ready, not started")
                return False
            if plan.by_rule and not self._recorded_grant(plan=plan, report=report):
                return False
            run = self.launcher.start(
                spec=spec, runs=self.runs, claude_binary=self.config.claude_binary
            )
        except (LaunchError, WorktreeError, OSError) as problem:
            self._failed_start(plan=plan, problem=problem, report=report)
            return False
        run = replace(run, is_backlog=plan.is_backlog)
        self.runs.save(run=run)
        self.store.edit(
            task_id=task_id,
            message=f"background {plan.phase} run started",
            change=lambda task: _mark_started(task=task, plan=plan, run=run),
        )
        report.note(text=f"{task_id}: {plan.phase} run started")
        return True

    def _is_still_planned(self, *, plan: Plan) -> bool:
        """Whether the task as it is on file now still asks for this same run. Making a worktree
        takes a while, and a go, a reply or another card may have come in meanwhile; the next
        pass plans with those."""
        task = self.store.get(task_id=plan.task.task_id)
        if task is None:
            return False
        config, now = self.config, self.now
        if plan.by_rule:
            # A rule may have been removed or run out while the run was made ready.
            config, now = self._settings_now(), self.clock()
            if config is None or not config.is_enabled_here:
                return False
        has_session = bool(self.sessions.sessions_for(task_id=task.task_id))
        current = plan_for(task=task, config=config, has_session=has_session, now=now)
        return (
            current is not None
            and current.phase == plan.phase
            and current.by_rule == plan.by_rule
            and current.messages == plan.messages
            and current.task.card == plan.task.card
        )

    def _settings_now(self) -> RunnerConfig | None:
        """The settings as they are on disk now; None, so rule work waits, when unreadable."""
        try:
            return self.fresh_config()
        except Exception:  # noqa: BLE001
            return None

    def _with_repo(self, *, plan: Plan) -> Plan:
        """The plan with the repository a reply names, for code work whose card has none: a card
        a session wrote says it only in words. Starting the run puts it on file."""
        task = plan.task
        is_known = self.config.repo(key=task.field(key=FIELD_REPO)) is not None
        if task.kind != CODE_KIND or is_known:
            return plan
        # A task an approved lead plan handed out names its repository in its card.
        texts = plan.messages or ((task.card,) if task.source == LEAD_TASK_SOURCE else ())
        key = _repo_named_in(texts=texts, config=self.config)
        return replace(plan, task=task.with_fields(fields={FIELD_REPO: key})) if key else plan

    def _default_cwd(self) -> Path:
        return self.config.default_cwd or Path.home()

    def _card_cwd(self, *, task: Task) -> Path:
        """Where the task was sent from, else the usual folder; never the home folder or
        above it, because a run can read the folder it starts in."""
        home = Path.home()
        said_in = task.field(key="said_in")
        for folder in (Path(said_in) if said_in else None, self.config.default_cwd):
            if folder is not None and folder.is_dir() and not home.is_relative_to(folder):
                return folder
        neutral = self.runs.work_dir(task_id=task.task_id) / CARD_CWD_NAME
        neutral.mkdir(exist_ok=True)
        return neutral

    def _trusted(self, *, policy: RunPolicy, is_full_trust: bool) -> RunPolicy:
        """`policy` at the given trust level; under full trust, also the repositories, the
        hard stops and the files that decide what the guard allows."""
        if not is_full_trust:
            return policy
        repos = tuple(
            RepoRule(path=repo.path, base=repo.base.removeprefix(REMOTE_PREFIX), own=repo.own)
            for repo in self.config.repos
        )
        folder = self.runs.work_dir(task_id=policy.task_id)
        protected = (
            str(folder / POLICY_FILE_NAME),
            str(folder / GUARD_LOG_FILE_NAME),
            str(config_path()),
        )
        return dataclasses.replace(
            policy,
            trust=TRUST_FULL,
            repos=repos,
            hard_stops=self.config.hard_stops,
            protected=protected,
        )

    def _card_spec(self, *, plan: Plan) -> LaunchSpec:
        task = plan.task
        cwd = self._card_cwd(task=task)
        limits = self.config.card
        return LaunchSpec(
            task_id=task.task_id,
            cwd=cwd,
            prompt=card_prompt(
                task=task,
                cards_dir=task_cards_dir(),
                repo_keys=[repo.key for repo in self.config.repos],
                corrections=plan.messages,
            ),
            schema=CARD_SCHEMA,
            limits=limits,
            policy=self._trusted(
                is_full_trust=self.config.is_full_trust,
                policy=RunPolicy(
                    task_id=task.task_id,
                    phase=PHASE_CARD,
                    cwd=cwd,
                    mcp_read=limits.mcp_read,
                    allow_web_search=limits.allow_web_search,
                )
            ),
            session_id=str(uuid.uuid4()),
            # A card run writes nothing, not even where it starts.
            sandbox=Sandbox(read_only=(str(cwd),), read=self.read_roots),
        )

    def _has_transcript(self, *, session_id: str) -> bool:
        if not session_id or not self.projects_dir.is_dir():
            return False
        return any(self.projects_dir.glob(f"*/{session_id}{TRANSCRIPT_SUFFIX}"))

    def _work_spec(self, *, plan: Plan) -> LaunchSpec:
        task = plan.task
        # Work the rule started runs sandboxed whatever the settings' trust.
        is_full_trust = self.config.is_full_trust and not _is_sandboxed(plan=plan)
        results = self._results_dir(task_id=task.task_id)
        results.mkdir(parents=True, exist_ok=True)
        repo_key = task.field(key=FIELD_REPO)
        repo = self.config.repo(key=repo_key)
        branch, base, worktree, bash_allow = "", "", "", ()
        sandbox = Sandbox(
            write=(str(results),),
            read=self.read_roots,
            read_only=settings_paths(folder=results),
        )
        if task.kind == CODE_KIND:
            if repo is None:
                known = ", ".join(sorted(repo.key for repo in self.config.repos)) or "none yet"
                raise LaunchError(
                    f"the card names no repository this runner knows ({repo_key or 'none'}). "
                    f"Reply with one of these: {known}. Or add it to task-runner.json."
                )
            cwd, branch = ensure_worktree(repo=repo, task=task, prefix=self.config.branch_prefix)
            worktree, base, bash_allow = str(cwd), repo.base, repo.bash_allow
            roots: tuple[Path, ...] = (cwd, results)
            sandbox = Sandbox(
                write=(str(results), *repo.sandbox_write),
                read=(*self.read_roots, *repo.sandbox_write),
                read_only=(
                    *git_internals(worktree=cwd, repo=repo.path),
                    *settings_paths(folder=cwd),
                ),
                domains=repo.sandbox_domains,
                is_local_network_open=repo.sandbox_local_network,
            )
        else:
            # It starts in its results folder: the sandbox lets a run write where it starts.
            cwd = results
            roots = (results,)
        reading_root = repo.path if repo is not None and repo.path.is_dir() else self._default_cwd()
        previous = task.field(key=FIELD_SESSION)
        is_resume = plan.is_resume and self._has_transcript(session_id=previous)
        prompt = (
            resume_prompt(task_id=task.task_id, messages=plan.messages)
            if is_resume
            else work_prompt(
                task=task,
                cwd=cwd,
                roots=roots,
                results_dir=results,
                branch=branch,
                base=base,
                test_commands=bash_allow,
                reading_root=reading_root,
                domains=sandbox.domains,
                is_full_trust=is_full_trust,
            )
        )
        limits = self.config.work
        return LaunchSpec(
            task_id=task.task_id,
            cwd=cwd,
            prompt=prompt,
            schema=WORK_SCHEMA,
            limits=limits,
            policy=self._trusted(
                is_full_trust=is_full_trust,
                policy=RunPolicy(
                    task_id=task.task_id,
                    phase=PHASE_WORK,
                    cwd=cwd,
                    roots=roots,
                    branch=branch,
                    bash_allow=tuple(tuple(command.split()) for command in bash_allow),
                    mcp_read=limits.mcp_read,
                    allow_web_search=limits.allow_web_search,
                )
            ),
            session_id=previous if is_resume else str(uuid.uuid4()),
            is_resume=is_resume,
            worktree=worktree,
            branch=branch,
            sandbox=sandbox,
        )


def _with_published(*, output: RunOutput, published: Published) -> RunOutput:
    """The run's output with the pull request's address and the push's outcome added."""
    if not output.is_ok:
        detail = f"{output.detail} {published.note}".strip()
        return dataclasses.replace(output, detail=detail)
    structured = dict(output.structured)
    structured["pr_url"] = published.pr_url
    if published.note:
        said = structured.get("result") if isinstance(structured.get("result"), str) else ""
        structured["result"] = f"{said}\n\n{published.note}".strip()
    return dataclasses.replace(output, structured=structured)


def _read_held(*, path: Path) -> dict[str, str]:
    """The title and description a held run left for its pull request, if any."""
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(held, dict):
        return {}
    return {key: value for key, value in held.items() if isinstance(value, str)}


def _with_push(*, task: Task, published: Published) -> Task:
    """The task after a push its owner asked for: the outcome added, the request read."""
    note = published.note or NOTHING_TO_PUSH
    said = task.section(name=TASK_SECTION_RESULT)
    fields: dict[str, object] = {
        MESSAGES_READ_FIELD: str(
            sum(1 for message in messages(task=task) if message.author == AUTHOR_YOU)
        )
    }
    if published.pr_url:
        fields["pr"] = published.pr_url
    return (
        task.with_section(name=TASK_SECTION_RESULT, text=f"{said}\n\n{note}".strip())
        .with_fields(fields=fields)
        .with_log_entry(event="pushed on request")
    )


def _owes_receipt(*, task: Task, reason: str) -> bool:
    """Whether the task's go has not been answered with this reason yet."""
    seen_go = task.go_by
    is_on_file = task.field(key=FIELD_SEEN_GO) == seen_go and task.field(key=FIELD_WAIT) == reason
    return bool(go_stamp(task=task)) and not is_on_file


def _with_waiting_receipt(*, task: Task, seen_go: str, reason: str) -> Task:
    """The task saying its go was seen and why it waits. A go given since is left for the next
    pass, and the time it was first seen is kept when only the reason changes."""
    if task.go_by != seen_go or task.step != TASK_STEP_GO:
        return task
    is_same_go = task.field(key=FIELD_SEEN_GO) == seen_go
    first_seen = task.field(key=FIELD_SEEN_AT) if is_same_go else ""
    return task.with_fields(
        fields={
            FIELD_SEEN_GO: seen_go,
            FIELD_SEEN_AT: first_seen or now_stamp(),
            FIELD_WAIT: reason,
            FIELD_MACHINE: machine_name(),
        }
    ).with_log_entry(event=f"go seen by the runner, waiting: {reason}")


def _started_receipt(*, task: Task, run: Run) -> dict[str, object]:
    """The receipt fields of a work run that started: the go it answers and when it was first
    seen, which is now unless an earlier pass already saw it."""
    seen_go = task.go_by
    is_same_go = task.field(key=FIELD_SEEN_GO) == seen_go
    first_seen = task.field(key=FIELD_SEEN_AT) if is_same_go else ""
    return {FIELD_SEEN_GO: seen_go, FIELD_SEEN_AT: first_seen or run.started_at, FIELD_WAIT: ""}


def _is_sandboxed(*, plan: Plan) -> bool:
    """Whether the run is held to the sandbox: work the rule started on this card stays there,
    even after a go, so the rule's start never turns into a full-trust run."""
    task = plan.task
    return plan.by_rule or task.field(key=FIELD_GRANTED_CARD) == task.card_mark


def _granted(*, task: Task, started_at: str) -> dict[str, object]:
    """The rule's start, kept apart from `go_by`. A resume keeps the first start's record."""
    if task.field(key=FIELD_GRANTED_CARD) == task.card_mark:
        return {FIELD_RULE_WAIT: ""}
    return {
        FIELD_GRANTED_BY: f"{GRANTED_BY_RULE} {task.goal} {started_at}",
        FIELD_GRANTED_CARD: task.card_mark,
        FIELD_GRANTED_SEEN: "",
        FIELD_RULE_WAIT: "",
    }


def _mark_started(*, task: Task, plan: Plan, run: Run) -> Task:
    """Record on the task that a run has it, and that the run was given Chris's messages."""
    is_card = plan.phase == PHASE_CARD
    handed_over = sum(1 for message in messages(task=plan.task) if message.author == AUTHOR_YOU)
    fields: dict[str, object] = {
        FIELD_RUN: RUN_BACKGROUND,
        FIELD_STATE: STATE_PREPARING if is_card else STATE_WORKING,
        FIELD_MACHINE: machine_name(),
        FIELD_STARTED: run.started_at,
        MESSAGES_READ_FIELD: str(handed_over),
        FIELD_START_FAILED_AT: "",
        FIELD_BACKLOG: BACKLOG_YES if plan.is_backlog else "",
        FIELD_CLAIM_SEEN: plan.task.field(key=FIELD_CLAIM),
        FIELD_READ_BEFORE: "",
    }
    if is_card:
        read_so_far = handed_over - len(unread(task=plan.task))
        fields[FIELD_READ_BEFORE] = plan.task.field(key=FIELD_READ_BEFORE) or str(read_so_far)
    if not is_card:
        fields.update({"step": TASK_STEP_WORKING, FIELD_SESSION: run.session_id})
        if plan.by_rule:
            fields.update(_granted(task=task, started_at=run.started_at))
        else:
            fields.update(_started_receipt(task=plan.task, run=run))
        if plan.task.field(key=FIELD_REPO):
            fields[FIELD_REPO] = plan.task.field(key=FIELD_REPO)
        if run.worktree:
            fields.update({"worktree": run.worktree, "branch": run.branch})
    task = task.with_fields(fields=fields)
    if is_card and plan.task.has_card:
        # What he said about a card is what the next cards of this kind learn from.
        for message in unread(task=plan.task):
            task = task.with_line_appended(
                name=TASK_SECTION_FEEDBACK,
                line=f"- {now_stamp()} {TASK_FEEDBACK_GENERAL_LINE}: {message.text}",
            )
    if plan.by_rule and not plan.is_resume:
        return task.with_log_entry(event=f"background {plan.phase} run started by rule, no go")
    return task.with_log_entry(event=f"background {plan.phase} run started")
