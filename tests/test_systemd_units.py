"""The Linux systemd units for the background runner, and the script that installs them."""

import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SYSTEMD_DIR = REPO_ROOT / "systemd"
RUNNER_SERVICE = SYSTEMD_DIR / "spine-task-runner.service"
RUNNER_TIMER = SYSTEMD_DIR / "spine-task-runner.timer"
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


def run_install(*, home: Path, bin_dir: Path, log: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SYSTEMCTL_LOG": str(log),
    }
    return subprocess.run(
        ["bash", str(INSTALL_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_install_copies_units_reloads_and_enables_the_timer_and_can_be_rerun(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text(FAKE_SYSTEMCTL)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "systemctl.log"

    first = run_install(home=home, bin_dir=bin_dir, log=log)
    second = run_install(home=home, bin_dir=bin_dir, log=log)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    target = home / ".config" / "systemd" / "user"
    assert (target / RUNNER_SERVICE.name).read_text() == RUNNER_SERVICE.read_text()
    assert (target / RUNNER_TIMER.name).read_text() == RUNNER_TIMER.read_text()
    assert (home / ".local" / "state" / "spine").is_dir()
    one_install = [
        "--user daemon-reload",
        f"--user enable {RUNNER_TIMER.name}",
        f"--user restart {RUNNER_TIMER.name}",
    ]
    assert log.read_text().splitlines() == one_install + one_install
