#!/usr/bin/env bash
# UserPromptSubmit for the task ledger. `later:` / `track:` / `missed:` save a task and stop
# the prompt; `card:`, `?`, a go and "no card" act on the session's task; every prompt gets
# the card rule. The work is in `spine taskprompt handle`, which prints what to emit.
# Always exits 0: a hook problem must never swallow a prompt.
set -uo pipefail
[[ -n "${SPINE_DISABLED:-}" ]] && exit 0
command -v spine >/dev/null 2>&1 || exit 0

payload="$(cat 2>/dev/null || true)"
[[ -z "$payload" ]] && exit 0

output="$(printf '%s' "$payload" | spine taskprompt handle 2>/dev/null)" || exit 0
[[ -n "$output" ]] && printf '%s\n' "$output"
exit 0
