"""The lead's plan for one milestone, as the model returns it and the plan file shows it."""

from __future__ import annotations

from dataclasses import dataclass

from .manifest import Manifest

# Each section's field in the model's JSON, its heading in the plan file, and the fields of
# one entry, in the order they are written.
SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("dates", "Dates", ("when", "what", "basis")),
    ("deliverables", "Deliverables", ("what", "done_when")),
    ("risks", "Risks", ("risk", "mitigation")),
    ("open_questions", "Open questions", ("question", "how_it_gets_answered")),
    ("needs_decision", "Needs your decision", ("question", "recommendation", "if_wrong")),
    ("decided", "Decided by the lead", ("decision", "why")),
    ("alternatives", "Alternatives", ("option", "why_not")),
    ("outside_brief", "Outside the brief", ("idea", "why")),
)


@dataclass(frozen=True, slots=True)
class LeadPlan:
    """A plan Chris approves once: a summary, its sections, and the tasks it would create."""

    project: str
    milestone: str
    milestone_title: str
    summary: str
    sections: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]
    manifest: Manifest

    def entries(self, *, field: str) -> tuple[tuple[str, ...], ...]:
        """The entries of one section, each as its values in the section's field order."""
        for name, rows in self.sections:
            if name == field:
                return rows
        return ()
