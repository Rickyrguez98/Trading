"""The daily recommendations as a macOS system task, so they run with the app closed.

While Finance Bull is open it computes the next session's recommendations
after each New York close itself. This task covers the time it is closed:
a LaunchAgent (``~/Library/LaunchAgents/local.financebull.daily.plist``)
makes launchd run

    python -m trading_app.daily_task run --root <project>

(the same as ``python -m trading_app.services.recommendations --if-due``)
every hour at :25 and when you log in. The command reads one file and exits
unless a close has no run yet and the market is not open, so almost every
check does nothing; hourly rather than at one fixed time so it keeps working
across daylight-saving changes and time zones. If the Mac was asleep, launchd
runs the missed check when it wakes. Output goes to ``data/app/daily-task.log``.

Finance Bull installs the task, or updates it if the project moved, each time
it opens. To turn it off (the app then leaves it off):

    python -m trading_app.daily_task off
    python -m trading_app.daily_task on
    python -m trading_app.daily_task status
"""
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict

LABEL = "local.financebull.daily"
AGENTS = Path.home() / "Library" / "LaunchAgents"
PROJECT = Path(__file__).resolve().parents[2]

Runner = Callable[..., subprocess.CompletedProcess]


class DailyTaskError(RuntimeError):
    pass


def plist_path(agents_dir: Path = AGENTS) -> Path:
    return agents_dir / f"{LABEL}.plist"


def off_marker(root: Path) -> Path:
    return root / "data" / "app" / "daily-task.off"


def log_path(root: Path) -> Path:
    return root / "data" / "app" / "daily-task.log"


def plist_for(root: Path, python: Path) -> Dict[str, Any]:
    log = str(log_path(root))
    return {
        "Label": LABEL,
        "ProgramArguments": [str(python), "-m", "trading_app.daily_task", "run", "--root", str(root)],
        "WorkingDirectory": str(root),
        "StartCalendarInterval": {"Minute": 25},       # every hour at :25
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _loaded(runner: Runner) -> bool:
    return runner(["launchctl", "print", f"{_domain()}/{LABEL}"], capture_output=True, text=True).returncode == 0


def install(root: Path, python: Path, *, agents_dir: Path = AGENTS, runner: Runner = subprocess.run,
            sleep: Callable[[float], None] = time.sleep) -> str:
    """Write the LaunchAgent and load it. Returns "installed", "updated" or "unchanged"."""
    path = plist_path(agents_dir)
    data = plistlib.dumps(plist_for(root, python))
    old = path.read_bytes() if path.exists() else None
    loaded = _loaded(runner)
    if old == data and loaded:
        return "unchanged"
    agents_dir.mkdir(parents=True, exist_ok=True)
    log_path(root).parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if loaded:
        runner(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True, text=True)
    err = ""
    for _ in range(5):                       # bootout finishes asynchronously; bootstrap can briefly fail
        r = runner(["launchctl", "bootstrap", _domain(), str(path)], capture_output=True, text=True)
        if r.returncode == 0:
            return "updated" if old is not None else "installed"
        err = (r.stderr or r.stdout or "").strip()
        sleep(0.5)
    raise DailyTaskError(f"launchctl could not load {path}: {err}")


def turn_off(root: Path, *, agents_dir: Path = AGENTS, runner: Runner = subprocess.run) -> None:
    """Unload and delete the LaunchAgent, and remember not to reinstall it."""
    if _loaded(runner):
        runner(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True, text=True)
    plist_path(agents_dir).unlink(missing_ok=True)
    off_marker(root).parent.mkdir(parents=True, exist_ok=True)
    off_marker(root).write_text("The daily task was turned off: python -m trading_app.daily_task on\n",
                                encoding="utf-8")


def turn_on(root: Path, python: Path, **kw) -> str:
    off_marker(root).unlink(missing_ok=True)
    return install(root, python, **kw)


def ensure(root: Path, python: Path, *, platform: str = sys.platform, **kw) -> str:
    """What the app calls when it opens: install or update the task unless it was turned off."""
    if platform != "darwin":
        return "unsupported"
    if off_marker(root).exists():
        return "off"
    try:
        return install(root, python, **kw)
    except (OSError, DailyTaskError) as exc:
        return f"failed: {exc}"


def status(root: Path, *, agents_dir: Path = AGENTS, platform: str = sys.platform) -> Dict[str, Any]:
    """Cheap (no launchctl): "on", "off", "missing", "elsewhere" (another folder) or "unsupported"."""
    if platform != "darwin":
        return {"state": "unsupported"}
    if off_marker(root).exists():
        return {"state": "off"}
    path = plist_path(agents_dir)
    try:
        args = plistlib.loads(path.read_bytes()).get("ProgramArguments", [])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {"state": "missing"}
    here = "--root" in args and args.index("--root") + 1 < len(args) and Path(args[args.index("--root") + 1]) == root
    return {"state": "on" if here else "elsewhere", "plist": str(path)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m trading_app.daily_task",
                                description="The Finance Bull daily recommendations as a macOS system task.")
    p.add_argument("action", choices=("on", "off", "status", "run"),
                   help="run = the check launchd runs: compute the recommendations if a close is due")
    p.add_argument("--root", default=str(PROJECT))
    p.add_argument("--python", default=sys.executable, help="interpreter the task runs (default: this one)")
    args = p.parse_args(argv)
    if args.action == "run":
        from .services.recommendations import main as recommend

        return recommend(["--root", str(Path(args.root).resolve()), "--if-due"])
    if sys.platform != "darwin":
        print("The daily task is a macOS LaunchAgent; on other systems use cron or a scheduler.", file=sys.stderr)
        return 2
    root = Path(args.root).resolve()
    if args.action == "on":
        print(f"daily task {turn_on(root, Path(args.python))}: {plist_path()}")
    elif args.action == "off":
        turn_off(root)
        print("daily task off: removed, and Finance Bull will not reinstall it (python -m trading_app.daily_task on)")
    else:
        st = status(root)
        print(f"daily task: {st['state']}" + (f" ({st['plist']})" if st.get("plist") else ""))
        try:
            tail = log_path(root).read_text(encoding="utf-8").splitlines()[-5:]
        except OSError:
            tail = []
        for line in tail:
            print("  " + line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
