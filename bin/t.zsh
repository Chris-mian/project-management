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
  # Options first and `--` before the title, so a title like "-h ..." is saved, not parsed.
  output="$("${SPINE_BIN:-spine}" task add --source t --wait-push 5 -- "$title")"
  status_code=$?
  if (( status_code != 0 )); then
    [[ -n "$output" ]] && print -r -- "$output"
    return $status_code
  fi
  local -a lines
  lines=("${(@f)output}")
  # Only a task id on the first line means a task was saved.
  if [[ ! "${lines[1]}" =~ '^[A-Za-z]+[0-9]+$' ]]; then
    print -u2 -r -- "t: nothing was saved"
    [[ -n "$output" ]] && print -u2 -r -- "$output"
    return 1
  fi
  print -r -- "Saved as ${lines[1]} · ${title} · ${lines[2]:-push state unknown}"
}
