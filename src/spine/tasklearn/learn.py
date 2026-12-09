"""Turn the Feedback lines in task files into edits of each kind's card template.

A new correction lands under Recently corrected with its date. When the model judges that it
says the same thing as a line already there, that line moves to the Permanent checklist, unless
the checklist is full (then it is proposed instead) or Chris undid that line before. Lines under
Recently corrected older than the expiry are dropped. Every template change is appended to the
change log in the tasks dir.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from ..classify.client import ClassifierRefusedError, ModelUnavailableError
from ..constants import (
    TASK_CARD_CHANGES_FILE_NAME,
    TASK_CHECKLIST_CAP,
    TASK_FEEDBACK_GENERAL_LINE,
    TASK_KINDS,
    TASK_RECENTLY_CORRECTED_EXPIRY_DAYS,
    TASK_SECTION_FEEDBACK,
    TASK_UNSET,
)
from ..paths import ensure_spine_home, spine_home, task_cards_dir
from ..task.model import Task
from ..task.store import TaskStore, directory_lock
from ..task.sync import sync
from .card import (
    CARD_ENCODING,
    CardTemplate,
    RecentEntry,
    default_card_text,
    normalized_line,
    parse_card,
    write_card_atomically,
)
from .constants import (
    ACTION_ADDED,
    ACTION_EXPIRED,
    ACTION_PROMOTED,
    ACTION_PROPOSED,
    ACTION_UNDONE,
    CARD_BULLET_PREFIX,
    CARD_FILE_SUFFIX,
    CHANGE_FIELD_SEPARATOR,
    CHANGE_LOG_HEADER,
    GENERAL_CARD_KIND,
    NO_TASK_IDS,
    TASKLEARN_LOCK_DIR_NAME,
    TASKLEARN_SYNC_MESSAGE,
)
from .judge import SameCorrectionJudge
from .ledger import LearnLedger

FEEDBACK_LINE_PATTERN = re.compile(r"^- (\d{4}-\d{2}-\d{2})(?:T\S*)? (.+?): (.+)$")
ACTION_REPEATED_UNDONE = "seen again in Recently corrected (undone before, so not promoted)"
CARD_KINDS: tuple[str, ...] = (
    *(kind for kind in TASK_KINDS if kind != TASK_UNSET),
    GENERAL_CARD_KIND,
)
FEEDBACK_KEY_SEPARATOR = "\n"


class UnknownCardError(LookupError):
    """No card template for that kind."""


class ChecklistLineError(IndexError):
    """No Permanent checklist line with that number."""


@dataclass(frozen=True, slots=True)
class FeedbackItem:
    """One feedback line from a task file, not yet filed."""

    task_id: str
    kind: str
    day: date
    text: str
    raw: str
    key: str


@dataclass(frozen=True, slots=True)
class CardChange:
    """One change to a card template, as written to the change log."""

    day: date
    kind: str
    action: str
    line: str
    task_ids: tuple[str, ...]

    def render(self) -> str:
        ids = ", ".join(self.task_ids) if self.task_ids else NO_TASK_IDS
        fields = (self.day.isoformat(), self.kind, self.action, self.line, ids)
        return f"{CARD_BULLET_PREFIX}{CHANGE_FIELD_SEPARATOR.join(fields)}"


@dataclass(frozen=True, slots=True)
class LearnResult:
    """What one run changed, how many feedback lines it filed, and anything worth saying."""

    changes: tuple[CardChange, ...]
    filed: int
    notes: tuple[str, ...] = ()
    written: tuple[Path, ...] = ()
    sync_reason: str | None = None


def card_kind_for(*, task_kind: str) -> str:
    """The card a task's corrections go to: its kind, or general when the kind is unset."""
    return task_kind if task_kind in CARD_KINDS else GENERAL_CARD_KIND


def card_path(*, cards_dir: Path, kind: str) -> Path:
    return cards_dir / f"{kind}{CARD_FILE_SUFFIX}"


def feedback_key(*, task_id: str, line: str) -> str:
    """Stable id for one feedback line of one task."""
    joined = f"{task_id}{FEEDBACK_KEY_SEPARATOR}{line.strip()}"
    return hashlib.sha256(joined.encode(CARD_ENCODING)).hexdigest()


def parse_feedback_line(*, line: str, today: date) -> tuple[date, str] | None:
    """(date, correction) from `- <timestamp> <card line>: <text>`; None for a non-bullet.

    A bullet without that shape is still a correction, dated today. The card line is kept as a
    prefix unless it is "general".
    """
    stripped = line.strip()
    if not stripped.startswith(CARD_BULLET_PREFIX):
        return None
    match = FEEDBACK_LINE_PATTERN.match(stripped)
    if match is None:
        day, text = today, stripped[len(CARD_BULLET_PREFIX) :]
    else:
        try:
            day = date.fromisoformat(match.group(1))
        except ValueError:
            day = today
        card_line, said = match.group(2).strip(), match.group(3).strip()
        text = said if card_line == TASK_FEEDBACK_GENERAL_LINE else f"{card_line}: {said}"
    cleaned = " ".join(text.split())
    return (day, cleaned) if cleaned else None


def pending_feedback(
    *, tasks: Sequence[Task], ledger: LearnLedger, today: date
) -> tuple[FeedbackItem, ...]:
    """Feedback lines not yet filed, oldest first; ties keep task and line order."""
    items: list[FeedbackItem] = []
    seen: set[str] = set()
    for task in tasks:
        for raw in task.section(name=TASK_SECTION_FEEDBACK).splitlines():
            parsed = parse_feedback_line(line=raw, today=today)
            key = feedback_key(task_id=task.task_id, line=raw)
            if parsed is None or key in seen or ledger.is_processed(feedback_key=key):
                continue
            seen.add(key)
            kind = card_kind_for(task_kind=task.kind)
            items.append(
                FeedbackItem(
                    task_id=task.task_id, kind=kind, day=parsed[0], text=parsed[1],
                    raw=raw.strip(), key=key,
                )
            )
    return tuple(sorted(items, key=lambda item: item.day))


def append_change_log(*, path: Path, changes: Sequence[CardChange]) -> None:
    """Add change lines to the log, writing its header first when the file is new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.is_file()
    with path.open("a", encoding=CARD_ENCODING) as handle:
        if is_new:
            handle.write(CHANGE_LOG_HEADER)
        for change in changes:
            handle.write(f"{change.render()}\n")


@contextmanager
def learn_lock() -> Iterator[None]:
    """One `spine tasklearn` writer at a time."""
    ensure_spine_home()
    with directory_lock(lock_dir=spine_home() / TASKLEARN_LOCK_DIR_NAME):
        yield


@dataclass
class CardLearner:
    """Holds the card templates being edited in one run, and what changed."""

    judge: SameCorrectionJudge | None
    ledger: LearnLedger
    cards_dir: Path
    today: date
    expiry_days: int = TASK_RECENTLY_CORRECTED_EXPIRY_DAYS
    checklist_cap: int = TASK_CHECKLIST_CAP
    changes: list[CardChange] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _cards: dict[str, CardTemplate] = field(default_factory=dict)
    _changed: set[str] = field(default_factory=set)
    _new_blocks: list[tuple[str, str]] = field(default_factory=list)
    _new_proposals: list[tuple[str, str, tuple[str, ...]]] = field(default_factory=list)
    _is_judge_down: bool = False

    @property
    def cutoff(self) -> date:
        return self.today - timedelta(days=self.expiry_days)

    def card(self, *, kind: str) -> CardTemplate:
        if kind not in self._cards:
            path = card_path(cards_dir=self.cards_dir, kind=kind)
            is_present = path.is_file()
            text = path.read_text(encoding=CARD_ENCODING) if is_present else ""
            self._cards[kind] = parse_card(text=text or default_card_text(kind=kind))
        return self._cards[kind]

    def _store(self, *, kind: str, card: CardTemplate) -> None:
        self._cards[kind] = card
        self._changed.add(kind)

    def _record(self, *, kind: str, action: str, line: str, task_ids: tuple[str, ...]) -> None:
        self.changes.append(
            CardChange(day=self.today, kind=kind, action=action, line=line, task_ids=task_ids)
        )

    def _is_blocked(self, *, kind: str, line: str) -> bool:
        key = normalized_line(text=line)
        if any(k == kind and normalized_line(text=b) == key for k, b in self._new_blocks):
            return True
        return self.ledger.is_blocked(kind=kind, line=line)

    def expire_all(self) -> None:
        """Drop Recently corrected lines older than the expiry from every existing card."""
        for kind in CARD_KINDS:
            if card_path(cards_dir=self.cards_dir, kind=kind).is_file():
                self.expire(kind=kind)

    def expire(self, *, kind: str) -> None:
        card = self.card(kind=kind)
        kept = tuple(e for e in card.recent if e.day is None or e.day >= self.cutoff)
        if len(kept) == len(card.recent):
            return
        for entry in card.recent:
            if entry not in kept:
                self._record(kind=kind, action=ACTION_EXPIRED, line=entry.text,
                             task_ids=entry.task_ids)
        self._store(kind=kind, card=card.with_lists(checklist=card.checklist, recent=kept))

    def _judged_match(self, *, kind: str, correction: str, earlier: Sequence[str]) -> int | None:
        if self.judge is None or self._is_judge_down or not earlier:
            return None
        try:
            return self.judge.same_as(kind=kind, correction=correction, earlier=earlier)
        except (ModelUnavailableError, ClassifierRefusedError) as failure:
            self._is_judge_down = True
            self.notes.append(
                f"same-correction check unavailable ({failure}); nothing promoted this run"
            )
            return None

    def _undone_lines(self, *, kind: str) -> tuple[str, ...]:
        """Lines undone before plus the repeats of them blocked earlier in this run."""
        lines = [*self.ledger.blocked_lines(kind=kind)]
        keys = {normalized_line(text=line) for line in lines}
        for block_kind, line in self._new_blocks:
            if block_kind == kind and normalized_line(text=line) not in keys:
                keys.add(normalized_line(text=line))
                lines.append(line)
        return tuple(lines)

    def _repeats_undone(self, *, kind: str, line: str) -> bool:
        """Whether `line` is, word for word or in the model's judgment, an undone line."""
        if self._is_blocked(kind=kind, line=line):
            return True
        undone = self._undone_lines(kind=kind)
        return self._judged_match(kind=kind, correction=line, earlier=undone) is not None

    def learn(self, *, item: FeedbackItem) -> None:
        """File one correction: promote, propose, refresh, or add under Recently corrected.

        Undone lines are judged first; a repeat of one is filed and blocked, never promoted.
        """
        card = self.card(kind=item.kind)
        checklist_keys = {normalized_line(text=line) for line in card.checklist}
        if normalized_line(text=item.text) in checklist_keys:
            return
        recent = tuple(entry.text for entry in card.recent)
        if self._repeats_undone(kind=item.kind, line=item.text):
            self._new_blocks.append((item.kind, item.text))
            index = self._judged_match(kind=item.kind, correction=item.text, earlier=recent)
            if index is None:
                self._add(item=item, card=card)
            else:
                self._new_blocks.append((item.kind, recent[index]))
                self._refresh(item=item, card=card, index=index, action=ACTION_REPEATED_UNDONE)
            return
        index = self._judged_match(kind=item.kind, correction=item.text, earlier=recent)
        if index is None:
            self._add(item=item, card=card)
        elif self._repeats_undone(kind=item.kind, line=recent[index]):
            self._new_blocks.append((item.kind, recent[index]))
            self._refresh(item=item, card=card, index=index, action=ACTION_REPEATED_UNDONE)
        elif len(card.checklist) >= self.checklist_cap:
            entry = self._refresh(item=item, card=card, index=index, action=None)
            self._new_proposals.append((item.kind, entry.text, entry.task_ids))
            self._record(kind=item.kind, action=ACTION_PROPOSED, line=entry.text,
                         task_ids=entry.task_ids)
        else:
            self._promote(item=item, card=card, index=index)

    def _add(self, *, item: FeedbackItem, card: CardTemplate) -> None:
        if item.day < self.cutoff:
            return
        entry = RecentEntry(text=item.text, day=item.day, task_ids=(item.task_id,))
        self._store(
            kind=item.kind, card=card.with_lists(checklist=card.checklist, recent=(*card.recent, entry))
        )
        self._record(kind=item.kind, action=ACTION_ADDED, line=item.text, task_ids=entry.task_ids)

    def _refresh(
        self, *, item: FeedbackItem, card: CardTemplate, index: int, action: str | None
    ) -> RecentEntry:
        entry = card.recent[index].merged_with(day=item.day, task_id=item.task_id)
        recent = (*card.recent[:index], entry, *card.recent[index + 1 :])
        self._store(kind=item.kind, card=card.with_lists(checklist=card.checklist, recent=recent))
        if action is not None:
            self._record(kind=item.kind, action=action, line=entry.text, task_ids=entry.task_ids)
        return entry

    def _promote(self, *, item: FeedbackItem, card: CardTemplate, index: int) -> None:
        entry = card.recent[index].merged_with(day=item.day, task_id=item.task_id)
        recent = (*card.recent[:index], *card.recent[index + 1 :])
        self._store(
            kind=item.kind, card=card.with_lists(checklist=(*card.checklist, entry.text), recent=recent)
        )
        self._record(kind=item.kind, action=ACTION_PROMOTED, line=entry.text,
                     task_ids=entry.task_ids)

    def commit(self, *, changes_path: Path) -> tuple[Path, ...]:
        """Write changed cards, the change log and the remembered blocks and proposals."""
        written: list[Path] = []
        for kind in sorted(self._changed):
            path = card_path(cards_dir=self.cards_dir, kind=kind)
            write_card_atomically(path=path, card=self._cards[kind])
            written.append(path)
        if self.changes:
            append_change_log(path=changes_path, changes=self.changes)
            written.append(changes_path)
        for kind, line in self._new_blocks:
            self.ledger.block(kind=kind, line=line)
        for kind, line, task_ids in self._new_proposals:
            self.ledger.propose(kind=kind, line=line, task_ids=task_ids)
        return tuple(written)


def _sync_written(*, written: Sequence[Path]) -> str | None:
    if not written:
        return None
    try:
        return sync(paths=written, message=TASKLEARN_SYNC_MESSAGE, wait_seconds=0).reason
    except OSError as failure:
        return f"sync failed: {failure}"


def apply_feedback(
    *,
    judge: SameCorrectionJudge | None,
    today: date | None = None,
    is_dry_run: bool = False,
    store: TaskStore | None = None,
    ledger: LearnLedger | None = None,
    cards_dir: Path | None = None,
    changes_path: Path | None = None,
) -> LearnResult:
    """File every unprocessed feedback line into its kind's card. A dry run writes nothing."""
    task_store = store if store is not None else TaskStore()
    learn_ledger = ledger if ledger is not None else LearnLedger()
    learner = CardLearner(
        judge=judge,
        ledger=learn_ledger,
        cards_dir=cards_dir if cards_dir is not None else task_cards_dir(),
        today=today if today is not None else date.today(),
    )
    log_path = changes_path or task_store.tasks_dir / TASK_CARD_CHANGES_FILE_NAME
    items = pending_feedback(tasks=task_store.all(), ledger=learn_ledger, today=learner.today)
    learner.expire_all()
    for item in items:
        learner.learn(item=item)
    if is_dry_run:
        return LearnResult(changes=tuple(learner.changes), filed=len(items),
                           notes=tuple(learner.notes))
    written = learner.commit(changes_path=log_path)
    learn_ledger.mark_processed(entries=[(i.key, i.task_id, i.raw) for i in items])
    return LearnResult(
        changes=tuple(learner.changes),
        filed=len(items),
        notes=tuple(learner.notes),
        written=written,
        sync_reason=_sync_written(written=written),
    )


def undo_permanent_line(
    *,
    kind: str,
    line_number: int,
    today: date | None = None,
    ledger: LearnLedger | None = None,
    cards_dir: Path | None = None,
    changes_path: Path | None = None,
) -> str:
    """Remove Permanent checklist line `line_number` (from 1) and block it from coming back."""
    directory = cards_dir if cards_dir is not None else task_cards_dir()
    path = card_path(cards_dir=directory, kind=kind)
    if kind not in CARD_KINDS or not path.is_file():
        raise UnknownCardError(f"no card template for kind {kind!r} at {path}")
    card = parse_card(text=path.read_text(encoding=CARD_ENCODING))
    if not 1 <= line_number <= len(card.checklist):
        raise ChecklistLineError(
            f"{kind} has {len(card.checklist)} Permanent checklist line(s); no line {line_number}"
        )
    removed = card.checklist[line_number - 1]
    remaining = (*card.checklist[: line_number - 1], *card.checklist[line_number:])
    write_card_atomically(path=path, card=card.with_lists(checklist=remaining, recent=card.recent))
    (ledger if ledger is not None else LearnLedger()).block(kind=kind, line=removed)
    log_path = changes_path or TaskStore().tasks_dir / TASK_CARD_CHANGES_FILE_NAME
    change = CardChange(day=today or date.today(), kind=kind, action=ACTION_UNDONE, line=removed,
                        task_ids=())
    append_change_log(path=log_path, changes=(change,))
    _sync_written(written=(path, log_path))
    return removed
