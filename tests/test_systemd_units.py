"""The Linux systemd units for the background runner, and the script that installs them."""

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SYSTEMD_DIR = REPO_ROOT / "systemd"
RUNNER_SERVICE = SYSTEMD_DIR / "spine-task-runner.service"
RUNNER_TIMER = SYSTEMD_DIR / "spine-task-runner.timer"
REVIEWS_SERVICE = SYSTEMD_DIR / "spine-reviews.service"
REVIEWS_TIMER = SYSTEMD_DIR / "spine-reviews.timer"
DASHBOARD_SERVICE = SYSTEMD_DIR / "spine-serve.service"
INSTALL_SCRIPT = SYSTEMD_DIR / "install.sh"
FAKE_SYSTEMCTL = "#!/bin/sh\n" + 'printf "%s\\n" "$*" >> "$SYSTEMCTL_LOG"\n'


def service_settings(*, path: Path, section: str) -> list[tuple[str, str]]:
    """Every `key=value` line in one section, in order. Unit files repeat keys such as
    Environment, which configparser refuses."""
    settings: list[tuple[str, str]] = []
    current = ""
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            continue
        if current == section and "=" in line:
            key, value = line.split("=", 1)
            settings.append((key.strip(), value.strip()))
    return settings


def test_runner_service_keeps_runs_alive_after_the_pass_exits() -> None:
    settings = service_settings(path=RUNNER_SERVICE, section="Service")
    assert ("KillMode", "process") in settings
    assert ("Type", "oneshot") in settings


def test_runner_service_sets_path_log_and_optional_machine_file() -> None:
    settings = service_settings(path=RUNNER_SERVICE, section="Service")
    environment = [value for key, value in settings if key == "Environment"]
    assert any(value.startswith("PATH=%h/.local/bin:") for value in environment)
    log_path = "append:%h/.local/state/spine/task-runner.log"
    assert ("StandardOutput", log_path) in settings
    assert ("StandardError", log_path) in settings
    assert ("EnvironmentFile", "-%h/.config/spine/task-runner.env") in settings
    assert ("ExecStart", "%h/.local/bin/spine taskrun tick") in settings


def test_runner_service_holds_no_machine_value() -> None:
    text = RUNNER_SERVICE.read_text()
    settings = service_settings(path=RUNNER_SERVICE, section="Service")
    assert not any("SPINE_TASK_PREFIX" in value for _, value in settings)
    assert "/home/" not in text
    assert "/Users/" not in text


def test_runner_timer_fires_every_minute_and_installs_into_timers_target() -> None:
    assert ("OnUnitActiveSec", "1min") in service_settings(path=RUNNER_TIMER, section="Timer")
    assert ("WantedBy", "timers.target") in service_settings(path=RUNNER_TIMER, section="Install")


@dataclass(frozen=True, slots=True)
class Machine:
    """A home folder with a stand-in `systemctl` that writes down every call."""

    home: Path
    bin_dir: Path
    log: Path

    @property
    def units(self) -> Path:
        return self.home / ".config" / "systemd" / "user"

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text(FAKE_SYSTEMCTL)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return Machine(home=home, bin_dir=bin_dir, log=tmp_path / "systemctl.log")


def run_install(
    *, machine: Machine, args: tuple[str, ...] = (), extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        "HOME": str(machine.home),
        "PATH": f"{machine.bin_dir}:{os.environ['PATH']}",
        "SYSTEMCTL_LOG": str(machine.log),
        **(extra_env or {}),
    }
    return subprocess.run(
        ["bash", str(INSTALL_SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_install_puts_only_the_runner_in_place_and_a_rerun_restarts_nothing(
    machine: Machine,
) -> None:
    first = run_install(machine=machine)
    after_first = machine.calls()
    second = run_install(machine=machine)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert sorted(path.name for path in machine.units.iterdir()) == [
        RUNNER_SERVICE.name,
        RUNNER_TIMER.name,
    ], "the dashboard and review units are installed only when named"
    assert (machine.units / RUNNER_SERVICE.name).read_text() == RUNNER_SERVICE.read_text()
    assert (machine.units / RUNNER_TIMER.name).read_text() == RUNNER_TIMER.read_text()
    assert (machine.home / ".local" / "state" / "spine").is_dir()
    assert after_first == [
        "--user daemon-reload",
        f"--user enable {RUNNER_TIMER.name}",
        f"--user restart {RUNNER_TIMER.name}",
    ]
    assert machine.calls()[len(after_first) :] == [
        "--user daemon-reload",
        f"--user enable {RUNNER_TIMER.name}",
        f"--user start {RUNNER_TIMER.name}",
    ]


def test_a_unit_put_in_place_by_hand_is_left_alone(machine: Machine) -> None:
    machine.units.mkdir(parents=True)
    local = machine.units / DASHBOARD_SERVICE.name
    edited = DASHBOARD_SERVICE.read_text().replace("spine serve", "spine serve --require-login")
    local.write_text(edited)

    result = run_install(machine=machine, args=("spine-serve",))

    assert result.returncode == 1
    assert "local changes" in result.stderr and "--force" in result.stderr
    assert local.read_text() == edited
    assert machine.calls() == ["--user daemon-reload"], "a skipped unit is not restarted"


def test_a_unit_edited_after_install_is_left_alone_and_the_rest_still_installs(
    machine: Machine,
) -> None:
    assert run_install(machine=machine).returncode == 0
    local = machine.units / RUNNER_SERVICE.name
    edited = local.read_text() + "Nice=10\n"
    local.write_text(edited)

    result = run_install(machine=machine, args=("spine-task-runner", "spine-reviews"))

    assert result.returncode == 1
    assert local.read_text() == edited
    assert (machine.units / REVIEWS_SERVICE.name).read_text() == REVIEWS_SERVICE.read_text()
    assert f"--user restart {REVIEWS_TIMER.name}" in machine.calls()
    assert machine.calls().count(f"--user enable {RUNNER_TIMER.name}") == 1


def test_force_replaces_an_edited_unit_and_keeps_a_backup(machine: Machine) -> None:
    machine.units.mkdir(parents=True)
    local = machine.units / RUNNER_SERVICE.name
    local.write_text("[Service]\nExecStart=/bin/true\n")

    result = run_install(machine=machine, args=("--force",))

    assert result.returncode == 0, result.stderr
    assert local.read_text() == RUNNER_SERVICE.read_text()
    backups = list(machine.units.glob(f"{RUNNER_SERVICE.name}.bak-*"))
    assert [backup.read_text() for backup in backups] == ["[Service]\nExecStart=/bin/true\n"]


def test_an_unedited_older_copy_is_replaced_by_the_repository_version(machine: Machine) -> None:
    assert run_install(machine=machine).returncode == 0
    older = "[Timer]\nOnUnitActiveSec=5min\n"
    (machine.units / RUNNER_TIMER.name).write_text(older)
    record = machine.home / ".local" / "state" / "spine" / "installed-units" / RUNNER_TIMER.name
    record.write_text(older)
    calls_before = len(machine.calls())

    result = run_install(machine=machine)

    assert result.returncode == 0, result.stderr
    assert (machine.units / RUNNER_TIMER.name).read_text() == RUNNER_TIMER.read_text()
    assert f"--user restart {RUNNER_TIMER.name}" in machine.calls()[calls_before:]


def test_install_writes_under_xdg_config_home(machine: Machine, tmp_path: Path) -> None:
    config_home = tmp_path / "xdg-config"

    result = run_install(machine=machine, extra_env={"XDG_CONFIG_HOME": str(config_home)})

    assert result.returncode == 0, result.stderr
    assert (config_home / "systemd" / "user" / RUNNER_SERVICE.name).is_file()
    assert not machine.units.exists()


def test_an_unknown_unit_name_changes_nothing(machine: Machine) -> None:
    result = run_install(machine=machine, args=("spine-nothing",))

    assert result.returncode == 2
    assert "no unit named spine-nothing" in result.stderr
    assert not machine.units.exists()
    assert machine.calls() == []
