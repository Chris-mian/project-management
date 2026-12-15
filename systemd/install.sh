#!/usr/bin/env bash
# Copies the systemd user units to ~/.config/systemd/user/, reloads systemd and enables the
# timers. Safe to re-run after editing a unit: the copies are replaced and the timers restarted.
#
# To remove a unit:
#   systemctl --user disable --now spine-task-runner.timer
#   rm ~/.config/systemd/user/spine-task-runner.{service,timer}
#   systemctl --user daemon-reload
set -euo pipefail

readonly SYSTEMD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly TARGET_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
# The units append their output here; systemd creates the log file but not its directory.
readonly STATE_DIR="$HOME/.local/state/spine"

mkdir -p "$TARGET_DIR" "$STATE_DIR"

timers=()
for unit in "$SYSTEMD_DIR"/*.service "$SYSTEMD_DIR"/*.timer; do
  [[ -e "$unit" ]] || continue
  install -m 0644 "$unit" "$TARGET_DIR/$(basename "$unit")"
  printf 'copied %s\n' "$(basename "$unit")"
  [[ "$unit" == *.timer ]] && timers+=("$(basename "$unit")")
done

systemctl --user daemon-reload
for timer in "${timers[@]}"; do
  systemctl --user enable "$timer"
  # restart, not start: a timer that is already running picks up an edited schedule.
  systemctl --user restart "$timer"
  printf 'enabled %s\n' "$timer"
done
