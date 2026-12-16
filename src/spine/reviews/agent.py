"""Running the review agent headless on a checkout and reading back its findings."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

from .checkout import CommentableLines
from .config import ReviewConfig
from .constants import (
    AGENT_FILE_SUFFIX,
    AGENT_TOOLS,
    AGENTS_DIR_PARTS,
    COMMITS_FILE_NAME,
    DIFF_FILE_NAME,
    ERROR_SNIPPET_CHARS,
    FRONTMATTER_FENCE,
    INLINE_AGENT_NAME,
    INTENT_MATCHES,
    JSON_FENCE_PATTERN,
    PROMPT_DESCRIPTION_MAX_CHARS,
    SECONDS_PER_MINUTE,
    SHORT_SNIPPET_CHARS,
    STAT_FILE_NAME,
)
from .model import AgentComment, AgentResult, PullRequest
from .shell import CommandError, CommandRunner

RESULT_SUCCESS = "success"

OUTPUT_CONTRACT = """
## What to return

End your answer with exactly one fenced ```json block and nothing after it. It must hold one
object with these keys:

- "description_summary": one sentence on what the change claims to do.
- "risks": a list, most severe first. Each item: {"id": "R1", "severity": "high|med|low",
  "intent_label": "contradicts-intent|unstated|matches-intent", "status":
  "CONFIRMED|SUSPECTED", "title": "...", "path": "file", "line": 123, "scenario": "concrete
  input or state that goes wrong", "fix_or_question": "..."}.
- "comments": a list of draft review comments. Each item: {"id": "C1", "risk_id": "R1",
  "path": "file", "line": 123, "body": "..."}.
- "summary_comment": {"body": "..."}.

Rules for comments:
- Never draft a comment for a matches-intent risk: the author already decided it, so it
  belongs at most in the summary.
- Draft a comment for every other risk, including small hardening asks with a concrete
  failure. The reviewer dismisses the ones not worth posting.
- "line" is a line number in the new version of the file, on a line the diff shows (an added
  or context line). A risk on a line outside the diff gets its comment anyway; it will be
  folded into the summary.
- Voice: plain and short, lowercase is fine, code in backticks. Ask a question when the
  author did not say whether the behavior is intended.

The summary is 2 to 4 sentences and leads with the bottom line.
"""

PROMPT_TEMPLATE = """Attack this pull request.

{repo}#{number} by {author}: {title}

Your working directory is a checkout of its head commit {head_sha}. You have file tools
only, no shell. The change from {merge_base} is already written out for you:

- `{inputs}/{stat}`: files changed, with line counts. Read it first.
- `{inputs}/{diff}`: the whole diff.
- `{inputs}/{commits}`: the commits in this pull request.

Read the diff, then the code around it in your working directory.

The description, as the author wrote it:

{description}
{contract}"""


class AgentError(RuntimeError):
    """The agent run failed or returned nothing usable. `cost_usd` is what it spent, or None
    when that is unknown."""

    def __init__(self, message: str, *, cost_usd: float | None = None) -> None:
        super().__init__(message)
        self.cost_usd = cost_usd


def build_prompt(
    *, pull_request: PullRequest, merge_base: str, description: str, inputs: Path
) -> str:
    return PROMPT_TEMPLATE.format(
        repo=pull_request.repo,
        number=pull_request.number,
        author=pull_request.author,
        title=pull_request.title,
        head_sha=pull_request.head_sha,
        merge_base=merge_base,
        inputs=str(inputs),
        stat=STAT_FILE_NAME,
        diff=DIFF_FILE_NAME,
        commits=COMMITS_FILE_NAME,
        description=description.strip()[:PROMPT_DESCRIPTION_MAX_CHARS] or "(empty)",
        contract=OUTPUT_CONTRACT,
    )


def _frontmatter_and_body(*, text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONTMATTER_FENCE:
        return {}, text
    closing = next(
        (index for index, line in enumerate(lines[1:], 1) if line.strip() == FRONTMATTER_FENCE),
        0,
    )
    fields = {}
    for line in lines[1:closing]:
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[closing + 1 :]).strip()


def inline_agent(*, agent: str, home: Path) -> str:
    """The user's agent file as an inline definition, keeping its prompt, description and model."""
    source = home.joinpath(*AGENTS_DIR_PARTS, agent + AGENT_FILE_SUFFIX)
    try:
        fields, prompt = _frontmatter_and_body(text=source.read_text(encoding="utf-8"))
    except OSError as cause:
        raise AgentError(f"cannot read the agent file {source}: {cause}", cost_usd=0.0) from cause
    definition = {"description": fields.get("description", agent), "prompt": prompt}
    if fields.get("model"):
        definition["model"] = fields["model"]
    return json.dumps({INLINE_AGENT_NAME: definition})


def agent_command(*, config: ReviewConfig, home: Path, inputs: Path) -> list[str]:
    """The headless command line; the prompt goes in on standard input."""
    return [
        config.claude_binary,
        "-p",
        "--restricted",
        "--tools",
        AGENT_TOOLS,
        "--add-dir",
        str(inputs),
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--agents",
        inline_agent(agent=config.agent, home=home),
        "--agent",
        INLINE_AGENT_NAME,
        "--output-format",
        "json",
        "--max-budget-usd",
        str(config.run_budget_usd),
    ]


def run_agent(
    *, run: CommandRunner, config: ReviewConfig, prompt: str, cwd: Path, home: Path, inputs: Path
) -> AgentResult:
    command = agent_command(config=config, home=home, inputs=inputs)
    try:
        output = run(
            command,
            timeout_seconds=config.run_minutes * SECONDS_PER_MINUTE,
            cwd=cwd,
            stdin_text=prompt,
        )
    except CommandError as failure:
        raise AgentError(str(failure)) from failure
    return parse_agent_output(output=output)


def _envelope(*, output: str) -> dict[str, object]:
    try:
        envelope = json.loads(output)
    except json.JSONDecodeError as cause:
        raise AgentError(
            "the agent did not print its JSON result: " + output[-SHORT_SNIPPET_CHARS:]
        ) from cause
    if not isinstance(envelope, dict):
        raise AgentError("the agent result is not an object")
    return envelope


def _cost(*, envelope: dict[str, object]) -> float:
    value = envelope.get("total_cost_usd")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _last_json_block(*, text: str, cost_usd: float) -> dict[str, object]:
    blocks = re.findall(JSON_FENCE_PATTERN, text, flags=re.DOTALL)
    if not blocks:
        raise AgentError(
            "the agent answered without a ```json block: " + text[-ERROR_SNIPPET_CHARS:],
            cost_usd=cost_usd,
        )
    try:
        found = json.loads(blocks[-1])
    except json.JSONDecodeError as cause:
        raise AgentError(
            f"the agent's json block does not parse: {cause}", cost_usd=cost_usd
        ) from cause
    if not isinstance(found, dict):
        raise AgentError("the agent's json block is not an object", cost_usd=cost_usd)
    return found


def parse_agent_output(*, output: str) -> AgentResult:
    """Read the agent's JSON envelope and the fenced findings block at the end of its answer."""
    envelope = _envelope(output=output)
    cost_usd = _cost(envelope=envelope)
    if envelope.get("is_error") or envelope.get("subtype") != RESULT_SUCCESS:
        raise AgentError(
            f"the agent stopped: {envelope.get('subtype')}: "
            + str(envelope.get("result") or "")[-ERROR_SNIPPET_CHARS:],
            cost_usd=cost_usd,
        )
    findings = _last_json_block(text=str(envelope.get("result") or ""), cost_usd=cost_usd)
    return _result_from(findings=findings, cost_usd=cost_usd)


def _result_from(*, findings: dict[str, object], cost_usd: float) -> AgentResult:
    risks = [risk for risk in findings.get("risks") or [] if isinstance(risk, dict)]
    settled = {str(risk.get("id")) for risk in risks if risk.get("intent_label") == INTENT_MATCHES}
    comments = tuple(
        _comment_from(raw=raw)
        for raw in findings.get("comments") or []
        if isinstance(raw, dict) and raw.get("body") and str(raw.get("risk_id")) not in settled
    )
    summary = findings.get("summary_comment")
    return AgentResult(
        description_summary=str(findings.get("description_summary") or ""),
        risks=risks,
        comments=comments,
        summary_body=str(summary.get("body") or "") if isinstance(summary, dict) else "",
        cost_usd=cost_usd,
    )


def _comment_from(*, raw: dict[str, object]) -> AgentComment:
    line = raw.get("line")
    return AgentComment(
        path=str(raw.get("path") or ""),
        line=line if isinstance(line, int) and not isinstance(line, bool) and line > 0 else None,
        body=str(raw["body"]),
        risk_id=str(raw.get("risk_id") or ""),
    )


def anchor_comments(*, result: AgentResult, commentable: CommentableLines) -> AgentResult:
    """Mark which comments land on a line GitHub will accept."""
    return replace(
        result,
        comments=tuple(
            replace(
                comment,
                is_in_diff=comment.line is not None
                and comment.line in commentable.get(comment.path, set()),
            )
            for comment in result.comments
        ),
    )
