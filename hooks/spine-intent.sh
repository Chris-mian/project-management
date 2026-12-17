#!/usr/bin/env bash
# Re-declares this session with the prompt as its intent, so the dashboard says what the
# session is doing now rather than where it started.
# Always exits 0: a declaration must never swallow a prompt.
set -uo pipefail
[[ -n "${SPINE_DISABLED:-}" ]] && exit 0
command -v spine >/dev/null 2>&1 || exit 0

payload="$(cat 2>/dev/null || true)"
source "$HOME/.claude/hooks/spine-session-id.sh"
session_id="$(spine_session_id "$payload")"
[[ -z "$session_id" ]] && exit 0

# One line, because the dashboard shows intent on one: newlines collapse and a long prompt
# is cut at the limit below rather than filling the card. The document picker gets a longer cut
# of the same flattened prompt, on the same line after a tab (collapsing whitespace removes any
# tab in the prompt itself).
read_prompt="$(printf '%s' "$payload" | python3 -c '
import json, re, sys

INTENT_LIMIT = 160
TASK_LIMIT = 1500
# Turns the harness delivers as prompts, and the task ledger capture and feedback prefixes
# (handled by spine-task-prompt.sh). None is what the session is doing, and each would push the
# last thing the human actually asked for off the dashboard card.
MACHINE_TURN_PATTERN = re.compile(
    r"^(<task-notification>|<local-command|<command-name|<bash-input>|Replying to this part"
    r"|\[Request interrupted|Caveat:|This session is being continued"
    r"|(?i:later|track|missed|card):)"
)
try:
    prompt = (json.load(sys.stdin) or {}).get("prompt") or ""
except Exception:
    sys.exit(0)
flat = " ".join(prompt.split())
if not flat or MACHINE_TURN_PATTERN.match(flat):
    sys.exit(0)
intent = flat[:INTENT_LIMIT] + ("…" if len(flat) > INTENT_LIMIT else "")
print(intent + "\t" + flat[:TASK_LIMIT])
' 2>/dev/null)"
[[ -z "$read_prompt" ]] && exit 0
intent="${read_prompt%%$'\t'*}"
task_text="${read_prompt#*$'\t'}"
[[ -z "$intent" ]] && exit 0

# With --session, a session bound to a task with a goal resolves to that goal's project from any
# folder, including one no project is registered for.
projects="$(spine context which --cwd "$PWD" --session "$session_id" 2>/dev/null | awk '{print $1}' | paste -sd, -)"
[[ -n "$projects" ]] && spine live declare --session "$session_id" --project "$projects" --intent "$intent" >/dev/null 2>&1

# Task-relevant documents, chosen by a model from every registered project, so this runs whether
# or not the folder attaches to one: once per session, or once per task when one is bound (a new
# task, or a goal set on one, picks again, naming the goal's must-read files first). Silent on
# every other prompt.
payload="$(spine context task --task "$task_text" --cwd "$PWD" --session "$session_id" 2>/dev/null)" || exit 0
[[ -n "$payload" ]] && printf '%s\n' "$payload"
exit 0
