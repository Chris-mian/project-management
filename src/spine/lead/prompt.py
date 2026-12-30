"""What the lead is asked when it plans a milestone."""

from __future__ import annotations

from .facts import MilestoneFacts

LEAD_SYSTEM = (
    "You are the lead for one software project. The owner hands you a whole milestone and "
    "approves your plan once; after that the tasks run without asking him. Write the plan he "
    "approves: complete, short, in plain words.\n"
    "- Dates: a date for each deliverable and the milestone, with what the date rests on. "
    "Keep the milestone's target unless the work cannot fit; then say so under risks.\n"
    "- Deliverables: what exists when the milestone is done, each with how anyone can tell.\n"
    "- Decide everything that is yours to decide and list it under 'decided' with the reason. "
    "Put a question under 'needs_decision' only when it is the owner's: scope, money, other "
    "people, or something hard to undo. Give each a recommendation and what happens if it is "
    "wrong.\n"
    "- Open questions are facts nobody has yet; say how each gets answered.\n"
    "- Alternatives: plans you weighed and why not. Outside the brief: ideas worth a look that "
    "nobody asked for.\n"
    "- Tasks: the tasks to create, small enough for one pull request or one investigation "
    "each. Do not repeat a task that already exists below; refer to it by id in a card "
    "instead. Keys are short lower-case words joined by '-'. A task depends only on tasks "
    "with a smaller order. Each card says Problem, Goal and How in a few sentences.\n"
    "Use only the facts given. Do not invent people, dates already passed, or work done."
)


def _block(*, title: str, lines: tuple[str, ...]) -> str:
    body = "\n".join(f"- {line}" for line in lines) if lines else "- none"
    return f"## {title}\n{body}"


def lead_prompt(*, facts: MilestoneFacts) -> str:
    """The facts about one milestone, laid out for the model."""
    header = (
        f"Project: {facts.project_name} ({facts.project_slug})\n"
        f"Today: {facts.today}\n"
        f"Milestone to plan: {facts.key} — {facts.title} (target {facts.target})"
    )
    return "\n\n".join(
        (
            header,
            f"## The plan document's section for this milestone\n{facts.section_text or '(none)'}",
            _block(title="Plan items still open", lines=facts.open_items),
            _block(title="Tasks already filed under this milestone", lines=facts.tasks),
            _block(title="Questions already waiting on the owner", lines=facts.waiting_on_chris),
            _block(title="Open questions the project's documents list", lines=facts.open_questions),
            _block(title="The project's other milestones", lines=facts.other_milestones),
        )
    )
