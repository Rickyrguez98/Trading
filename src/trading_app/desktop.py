"""Finance Bull as a Mac app: the local server plus a native window.

``python -m trading_app.desktop`` starts the app's server on 127.0.0.1 (or
reuses one already running on that port), starts the daily recommendations
scheduler and the live Yahoo stream, installs or updates the macOS daily task
that runs the recommendations while the app is closed (``trading_app.daily_task``;
turn it off with ``python -m trading_app.daily_task off``), and opens a native macOS window
(pywebview, i.e. WebKit) on the desk page: Portafolio, Bolsa,
Recomendaciones. Closing the window quits the app.

``python -m trading_app.mac_bundle`` wraps this in ``Finance Bull.app`` so it
opens from Launchpad, Spotlight or the Dock like any other app.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)
PROJECT = Path(__file__).resolve().parents[2]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _brand_the_process(icon: Path) -> None:
    """Show "Finance Bull" and its icon in the Dock and menu bar instead of "Python"."""
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle

        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Finance Bull"
        if icon.exists():
            NSApplication.sharedApplication().setApplicationIconImage_(NSImage.alloc().initWithContentsOfFile_(str(icon)))
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="finance-bull", description="Finance Bull desk as a Mac app window.")
    p.add_argument("--root", default=str(PROJECT), help="project folder (default: this checkout)")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args(argv)
    root = Path(args.root).resolve()
    os.chdir(root)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        import webview
    except ImportError:
        print("The Mac window needs pywebview: pip install -e \".[desktop]\"", file=sys.stderr)
        return 2

    url = f"http://127.0.0.1:{args.port}/mac"
    if _port_open(args.port):
        logger.info("an app server is already running on port %d: opening a window on it", args.port)
    else:
        import uvicorn

        try:
            from dotenv import load_dotenv

            load_dotenv(root / ".env")
        except ImportError:
            pass
        from trading_common.secrets import load_secrets

        load_secrets()
        from .services import DailyScheduler, Workflow, default_paths
        from .web.app import create_app

        wf = Workflow(default_paths(root))
        server = uvicorn.Server(uvicorn.Config(create_app(wf), host="127.0.0.1", port=args.port, log_level="warning"))
        threading.Thread(target=server.run, name="app-server", daemon=True).start()
        DailyScheduler(wf.recommender).start()
        for _ in range(100):
            if _port_open(args.port):
                break
            time.sleep(0.1)

    def _daily_task() -> None:
        from .daily_task import ensure

        logger.info("daily task (runs the recommendations with the app closed): %s",
                    ensure(root, Path(sys.executable)))

    threading.Thread(target=_daily_task, name="daily-task", daemon=True).start()
    _brand_the_process(root / "src/trading_app/web/static/brand/app-icon.png")
    webview.create_window("Finance Bull", url, width=1440, height=920, min_size=(960, 640))
    webview.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
