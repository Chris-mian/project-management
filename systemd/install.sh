#!/usr/bin/env bash
# Installs systemd user units into ${XDG_CONFIG_HOME:-~/.config}/systemd/user/, reloads systemd
# and enables them.
#
#   ./systemd/install.sh                        # the background runner only
#   ./systemd/install.sh spine-reviews          # name units to install others instead
#   ./systemd/install.sh --force spine-serve    # replace a unit edited in place, keeping a backup
#
# Safe to re-run. A unit file this script wrote and nobody has edited since is replaced by the
# repository's version; only units whose file changed are restarted. A unit file edited in
# place, or put there by hand, is left alone with a warning so local flags survive; --force
# copies it to <unit>.bak-<time> first. To remove a unit, see the README.
set -euo pipefail

readonly SYSTEMD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly TARGET_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
# The units append their output here; systemd creates the log file but not its directory.
readonly STATE_DIR="$HOME/.local/state/spine"
# A copy of each unit file as this script last wrote it, to tell local edits from old copies.
readonly RECORD_DIR="$STATE_DIR/installed-units"
readonly DEFAULT_UNIT="spine-task-runner"
readonly EXIT_SKIPPED=1
readonly EXIT_USAGE=2

is_forced=0
names=()
for arg in "$@"; do
  case "$arg" in
    --force) is_forced=1 ;;
    -*) printf 'unknown option: %s\n' "$arg" >&2; exit "$EXIT_USAGE" ;;
    *) name="${arg%.service}"; names+=("${name%.timer}") ;;
  esac
done
[[ ${#names[@]} -gt 0 ]] || names=("$DEFAULT_UNIT")

for name in "${names[@]}"; do
  if [[ ! -f "$SYSTEMD_DIR/$name.service" ]]; then
    printf 'no unit named %s in %s\n' "$name" "$SYSTEMD_DIR" >&2
    exit "$EXIT_USAGE"
  fi
done

mkdir -p "$TARGET_DIR" "$STATE_DIR" "$RECORD_DIR"

skipped=0
# Whether the last place_unit call wrote the file.
was_written=0

# Copies one unit file into place unless the copy there has local changes.
place_unit() {
  local source="$1"
  local unit target record backup
  unit="$(basename "$source")"
  target="$TARGET_DIR/$unit"
  record="$RECORD_DIR/$unit"
  was_written=0
  if [[ -e "$target" ]] && cmp -s "$source" "$target"; then
    install -m 0644 "$source" "$record"
    printf 'unchanged %s\n' "$unit"
    return 0
  fi
  if [[ -e "$target" ]] && ! { [[ -e "$record" ]] && cmp -s "$record" "$target"; }; then
    if [[ "$is_forced" -eq 0 ]]; then
      printf 'skipped %s: %s has local changes; re-run with --force to replace it (a backup is kept)\n' \
        "$unit" "$target" >&2
      skipped=$((skipped + 1))
      return 1
    fi
    backup="$target.bak-$(date +%Y%m%d-%H%M%S)"
    cp -p "$target" "$backup"
    printf 'backed up %s to %s\n' "$unit" "$backup"
  fi
  install -m 0644 "$source" "$target"
  install -m 0644 "$source" "$record"
  was_written=1
  printf 'installed %s\n' "$unit"
}

# What to enable for each name (its timer if it has one), and which of those changed.
to_enable=()
to_restart=" "
for name in "${names[@]}"; do
  is_whole=1
  is_changed=0
  for unit_file in "$SYSTEMD_DIR/$name.service" "$SYSTEMD_DIR/$name.timer"; do
    [[ -f "$unit_file" ]] || continue
    if ! place_unit "$unit_file"; then
      is_whole=0
    elif [[ "$was_written" -eq 1 ]]; then
      is_changed=1
    fi
  done
  if [[ "$is_whole" -eq 0 ]]; then
    continue
  fi
  enable_unit="$name.service"
  if [[ -f "$SYSTEMD_DIR/$name.timer" ]]; then
    enable_unit="$name.timer"
  fi
  to_enable+=("$enable_unit")
  if [[ "$is_changed" -eq 1 ]]; then
    to_restart+="$enable_unit "
  fi
done

systemctl --user daemon-reload
for unit in ${to_enable[@]+"${to_enable[@]}"}; do
  systemctl --user enable "$unit"
  if [[ "$to_restart" == *" $unit "* ]]; then
    # A unit already running picks up its edited file only on restart.
    systemctl --user restart "$unit"
    printf 'enabled and restarted %s\n' "$unit"
  else
    systemctl --user start "$unit"
    printf 'enabled %s\n' "$unit"
  fi
done

if [[ "$skipped" -gt 0 ]]; then
  printf '%d unit file(s) left as they were; see above\n' "$skipped" >&2
  exit "$EXIT_SKIPPED"
fi
