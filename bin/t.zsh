# `t <task>`: save a task to the ledger from any terminal, then say where it landed.
#
# Source this from ~/.zshrc:  source ~/dev/project-management/bin/t.zsh
# Waits up to 5 seconds for the push, so the reply says "on GitHub" only when it landed.
# Set SPINE_BIN to call a spine other than the one on PATH.

t() {
  if (( $# == 0 )); then
    print -u2 'usage: t <what to do>'
    return 2
  fi
  local title="$*"
  local output status_code
  output="$("${SPINE_BIN:-spine}" task add "$title" --source t --wait-push 5)"
  status_code=$?
  if (( status_code != 0 )); then
    [[ -n "$output" ]] && print -r -- "$output"
    return $status_code
  fi
  local -a lines
  lines=("${(@f)output}")
  print -r -- "Saved as ${lines[1]} · ${title} · ${lines[2]:-push state unknown}"
}
