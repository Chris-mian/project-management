#!/usr/bin/env bash
# PreToolUse on Edit|Write|MultiEdit|NotebookEdit and Agent|Workflow: refuses a file edit or
# agent launch until this session's task has a card on record (`spine guard card`). Exit 2
# refuses with the reason on stderr; every other path exits 0 so a gate problem never blocks
# ordinary work.
set -uo pipefail

[[ -n "${SPINE_DISABLED:-}" ]] && exit 0
[[ "${SPINE_TASK_GATE:-}" == "off" ]] && exit 0
command -v spine >/dev/null 2>&1 || exit 0

payload="$(cat 2>/dev/null || true)"
[[ -z "$payload" ]] && exit 0

hooks_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || exit 0
[[ -f "$hooks_dir/spine-session-id.sh" ]] || exit 0
source "$hooks_dir/spine-session-id.sh"
session_id="$(spine_session_id "$payload")"

# One line each: tool name, file path, agent type, transcript path.
fields="$(printf '%s' "$payload" | python3 -c '
import json, sys
try:
    parsed = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if not isinstance(parsed, dict):
    sys.exit(0)
tool_input = parsed.get("tool_input")
tool_input = tool_input if isinstance(tool_input, dict) else {}
values = (
    parsed.get("tool_name"),
    tool_input.get("file_path") or tool_input.get("notebook_path"),
    tool_input.get("subagent_type") or parsed.get("agent_type"),
    parsed.get("transcript_path"),
)
for value in values:
    print(str(value or "").replace("\n", " "))
' 2>/dev/null)" || exit 0

{
  IFS= read -r tool_name
  IFS= read -r file_path
  IFS= read -r agent_type
  IFS= read -r transcript_path
} <<< "$fields"
[[ -z "${tool_name:-}" ]] && exit 0

args=(guard card --tool "$tool_name")
[[ -n "$session_id" ]] && args+=(--session "$session_id")
[[ -n "${file_path:-}" ]] && args+=(--path "$file_path")
[[ -n "${agent_type:-}" ]] && args+=(--agent-type "$agent_type")
[[ -n "${transcript_path:-}" ]] && args+=(--transcript "$transcript_path")

spine "${args[@]}"
status=$?
[[ $status -eq 2 ]] && exit 2
exit 0
