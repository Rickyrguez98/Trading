"""Keys from the macOS Keychain: filled in only when missing, never printed."""
from __future__ import annotations

import subprocess

from trading_common import secrets
from trading_common.secrets import keychain_get as real_keychain_get   # conftest stubs the module's copy


class Done:
    def __init__(self, code, out=""):
        self.returncode, self.stdout = code, out


def test_keychain_lookup_asks_security_for_the_trading_app_item(monkeypatch):
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        return Done(0, "s3cret\n")

    monkeypatch.setattr(secrets.sys, "platform", "darwin")
    assert real_keychain_get("NEWSAPI_AI_KEY", runner=runner) == "s3cret"
    assert calls == [["security", "find-generic-password", "-s", "trading-app", "-a", "NEWSAPI_AI_KEY", "-w"]]
    assert real_keychain_get("X", runner=lambda argv, **kw: Done(44)) is None             # not stored
    monkeypatch.setattr(secrets.sys, "platform", "linux")
    assert real_keychain_get("X", runner=runner) is None                                    # no Keychain


def test_missing_keys_are_filled_and_explicit_ones_win(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "from-env")
    store = {"NEWSAPI_AI_KEY": "from-keychain", "FINNHUB_API_KEY": "other"}
    loaded = secrets.load_secrets(["NEWSAPI_AI_KEY", "FINNHUB_API_KEY", "FMP_API_KEY"], lookup=store.get)
    assert loaded == ["NEWSAPI_AI_KEY"]
    assert secrets.os.environ["NEWSAPI_AI_KEY"] == "from-keychain"
    assert secrets.os.environ["FINNHUB_API_KEY"] == "from-env"
    monkeypatch.delenv("NEWSAPI_AI_KEY")


def test_status_names_the_source_but_never_the_value(monkeypatch, capsys):
    monkeypatch.setenv("FINNHUB_API_KEY", "visible?")
    got = secrets.status(["NEWSAPI_AI_KEY", "FINNHUB_API_KEY", "FMP_API_KEY"],
                         lookup={"NEWSAPI_AI_KEY": "hidden"}.get)
    assert got == {"NEWSAPI_AI_KEY": "keychain (encrypted)", "FINNHUB_API_KEY": "environment (.env or shell)",
                   "FMP_API_KEY": "missing"}
    assert "hidden" not in str(got) and "visible?" not in str(got)


def test_a_broken_security_tool_is_not_fatal(monkeypatch):
    monkeypatch.setattr(secrets.sys, "platform", "darwin")

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 10)

    assert real_keychain_get("NEWSAPI_AI_KEY", runner=boom) is None
