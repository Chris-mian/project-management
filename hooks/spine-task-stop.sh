#!/usr/bin/env bash
# Stop hook for the task ledger. Blocks a turn's end at most once when the session's task
# record was left untouched after real work, when real work happened with no task on
# record, or when the final reply fails the reply check. `spine taskstop check` decides and
# prints {"decision":"block","reason":…} or nothing. Exits 0 on every path, and prints
# nothing when spine fails or prints nothing, so a hook problem never blocks ordinary work.
# SPINE_DISABLED or SPINE_TASK_GATE=off switches it off.
set -uo pipefail

[[ -n "${SPINE_DISABLED:-}" ]] && exit 0
[[ "${SPINE_TASK_GATE:-}" == "off" ]] && exit 0
command -v spine >/dev/null 2>&1 || exit 0

payload="$(cat 2>/dev/null || true)"
[[ -z "$payload" ]] && exit 0

session_id=""
hooks_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || hooks_dir=""
session_helper="$hooks_dir/spine-session-id.sh"
if [[ -n "$hooks_dir" && -f "$session_helper" ]]; then
  # shellcheck source=/dev/null
  source "$session_helper" 2>/dev/null && session_id="$(spine_session_id "$payload" 2>/dev/null || true)"
fi

# `--name=value` so a value that starts with a dash is never read as a flag.
args=(taskstop check)
[[ -n "$session_id" ]] && args+=("--session=$session_id")
decision="$(printf '%s' "$payload" | spine "${args[@]}" 2>/dev/null)" || exit 0
[[ -z "$decision" ]] && exit 0
printf '%s\n' "$decision"
exit 0
