"""The macOS daily task: the LaunchAgent the app installs. launchctl is faked; nothing touches ~/Library."""
from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path

from trading_app import daily_task as dt


class FakeLaunchctl:
    def __init__(self):
        self.calls, self.loaded, self.fail_bootstrap = [], False, 0

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1])
        verb = cmd[1]
        if verb == "print":
            return subprocess.CompletedProcess(cmd, 0 if self.loaded else 113, "", "")
        if verb == "bootout":
            self.loaded = False
        if verb == "bootstrap":
            if self.fail_bootstrap:
                self.fail_bootstrap -= 1
                return subprocess.CompletedProcess(cmd, 5, "", "Bootstrap failed: 5: Input/output error")
            self.loaded = True
        return subprocess.CompletedProcess(cmd, 0, "", "")


def test_the_task_runs_the_cheap_due_check_hourly(tmp_path):
    plist = dt.plist_for(tmp_path, Path("/venv/bin/python"))
    assert plist["ProgramArguments"] == ["/venv/bin/python", "-m", "trading_app.daily_task", "run",
                                         "--root", str(tmp_path)]
    assert plist["StartCalendarInterval"] == {"Minute": 25} and plist["RunAtLoad"] is True
    assert plist["StandardOutPath"].endswith("data/app/daily-task.log")


def test_run_is_the_if_due_check(tmp_path, capsys):
    (tmp_path / "data/app/recommendations").mkdir(parents=True)
    (tmp_path / "data/app/recommendations/latest.json").write_text('{"generated_at": "2099-01-01T00:00:00Z"}')
    assert dt.main(["run", "--root", str(tmp_path)]) == 0
    assert "not due" in capsys.readouterr().out


def test_install_then_unchanged_then_updated_when_the_project_moves(tmp_path):
    agents, lc = tmp_path / "LaunchAgents", FakeLaunchctl()
    lc.fail_bootstrap = 1                                                     # launchd still unloading
    kw = dict(agents_dir=agents, runner=lc, sleep=lambda s: None)
    assert dt.install(tmp_path / "a", Path("/py"), **kw) == "installed"
    assert dt.status(tmp_path / "a", agents_dir=agents, platform="darwin")["state"] == "on"
    assert dt.install(tmp_path / "a", Path("/py"), **kw) == "unchanged"
    assert lc.calls.count("bootstrap") == 2
    assert dt.install(tmp_path / "b", Path("/py"), **kw) == "updated"
    assert lc.calls[-2:] == ["bootout", "bootstrap"]
    assert plistlib.loads(dt.plist_path(agents).read_bytes())["WorkingDirectory"] == str(tmp_path / "b")
    assert dt.status(tmp_path / "a", agents_dir=agents, platform="darwin")["state"] == "elsewhere"


def test_turned_off_stays_off_when_the_app_opens(tmp_path):
    agents, lc = tmp_path / "LaunchAgents", FakeLaunchctl()
    kw = dict(agents_dir=agents, runner=lc, sleep=lambda s: None)
    assert dt.ensure(tmp_path, Path("/py"), platform="darwin", **kw) == "installed"
    dt.turn_off(tmp_path, agents_dir=agents, runner=lc)
    assert not dt.plist_path(agents).exists() and not lc.loaded
    assert dt.ensure(tmp_path, Path("/py"), platform="darwin", **kw) == "off"
    assert not dt.plist_path(agents).exists()
    assert dt.status(tmp_path, agents_dir=agents, platform="darwin")["state"] == "off"
    assert dt.turn_on(tmp_path, Path("/py"), **kw) == "installed"
    assert dt.ensure(tmp_path, Path("/py"), platform="linux", **kw) == "unsupported"


def test_a_launchd_failure_is_reported_not_raised(tmp_path):
    lc = FakeLaunchctl()
    lc.fail_bootstrap = 99
    out = dt.ensure(tmp_path, Path("/py"), platform="darwin", agents_dir=tmp_path / "LA", runner=lc,
                    sleep=lambda s: None)
    assert out.startswith("failed:") and "Input/output error" in out
