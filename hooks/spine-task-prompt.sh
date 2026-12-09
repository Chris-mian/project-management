#!/usr/bin/env bash
# UserPromptSubmit for the task ledger. `later:` / `track:` / `missed:` save a task and stop
# the prompt (attended sessions only); `card:`, `?`, a go and "no card" act on the session's
# task; every prompt gets the card rule. The work is in `spine taskprompt handle`, which prints
# what to emit. Always exits 0: a hook problem must never swallow or block a prompt.
set -uo pipefail
TASK_GATE_OFF_VALUE="off"

[[ -n "${SPINE_DISABLED:-}" ]] && exit 0
gate="$(printf '%s' "${SPINE_TASK_GATE:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
[[ "$gate" == "$TASK_GATE_OFF_VALUE" ]] && exit 0
command -v spine >/dev/null 2>&1 || exit 0

payload="$(cat 2>/dev/null || true)"
[[ -z "$payload" ]] && exit 0

# The session id comes from the shared helper, as in the gate hook. Without the helper the
# Python side resolves it in the same order, so the rule still prints. Values are passed as
# `--name=value` so one starting with a dash is never read as a flag.
args=(taskprompt handle)
hooks_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || hooks_dir=""
if [[ -n "$hooks_dir" && -f "$hooks_dir/spine-session-id.sh" ]]; then
  source "$hooks_dir/spine-session-id.sh"
  session_id="$(spine_session_id "$payload")"
  [[ -n "$session_id" ]] && args+=("--session=$session_id")
fi

# Any failure in spine, or nothing printed, means the prompt goes through untouched.
output="$(spine "${args[@]}" 2>/dev/null <<<"$payload")" || exit 0
[[ -z "$output" ]] && exit 0
printf '%s\n' "$output"
exit 0
