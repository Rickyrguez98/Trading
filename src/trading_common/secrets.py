"""API keys kept encrypted in the macOS Keychain instead of in plain text.

The Keychain stores each key encrypted and opens it only for your logged-in
macOS account, so the key never sits readable in ``.env`` or in the
repository. At start-up the CLIs and the app look up every known key that is
not already set in the environment (or ``.env``) and put it in their own
process environment, which the jobs they start inherit.

Store a key once (macOS asks for it at a hidden prompt; it is not echoed and
not saved in your shell history)::

    security add-generic-password -s trading-app -a NEWSAPI_AI_KEY -w

Check which keys are available, without showing them::

    python -m trading_common.secrets

Values are never printed or logged; only names are.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Callable, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

SERVICE = "trading-app"
KNOWN = ("NEWSAPI_AI_KEY", "FINNHUB_API_KEY", "IBKR_FLEX_TOKEN", "IBKR_FLEX_QUERY_ID",
         "ALPHAVANTAGE_API_KEY", "FMP_API_KEY")


def keychain_get(name: str, *, runner: Callable = subprocess.run) -> Optional[str]:
    """The value stored in the Keychain for ``name`` under the trading-app service, or None."""
    if sys.platform != "darwin":
        return None
    try:
        done = runner(["security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
                      capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    value = (done.stdout or "").strip() if done.returncode == 0 else ""
    return value or None


def load_secrets(names: Iterable[str] = KNOWN, *, lookup: Callable[[str], Optional[str]] = keychain_get) -> List[str]:
    """Fill in keys missing from the environment from the Keychain; returns the names loaded."""
    loaded = []
    for name in names:
        if (os.environ.get(name) or "").strip():
            continue                                   # an explicit environment / .env value wins
        value = lookup(name)
        if value:
            os.environ[name] = value
            loaded.append(name)
    if loaded:
        logger.info("loaded %s from the macOS Keychain", ", ".join(loaded))
    return loaded


def status(names: Iterable[str] = KNOWN, *, lookup: Callable[[str], Optional[str]] = keychain_get) -> Dict[str, str]:
    """Where each key would come from: "environment", "keychain" or "missing" -- never its value."""
    out = {}
    for name in names:
        if (os.environ.get(name) or "").strip():
            out[name] = "environment (.env or shell)"
        elif lookup(name):
            out[name] = "keychain (encrypted)"
        else:
            out[name] = "missing"
    return out


def main() -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    for name, where in status().items():
        print(f"{name:22} {where}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
