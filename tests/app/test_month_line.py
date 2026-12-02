"""The month of prices drawn behind each Portafolio row. No network: fake Yahoo throughout."""
from __future__ import annotations

import os
import time

import numpy as np
import pandas as pd
import pytest

from trading_app.services.market import MONTH_LINE, MarketData, MarketDataError


def _bars(idx):
    closes = 100 + np.arange(len(idx), dtype=float) / 10
    return pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e5}, index=idx)


def _thirty_minutes(symbol, interval, period):
    days = pd.bdate_range(end=pd.Timestamp("2026-12-01"), periods=30)          # more than a month: trimmed
    return _bars(pd.DatetimeIndex([d + pd.Timedelta(hours=9, minutes=30 + 30 * i) for d in days for i in range(13)]))


def _daily(symbol, start):
    return _bars(pd.bdate_range(end=pd.Timestamp("2026-12-01"), periods=400))


def _market(tmp_path, intraday=_thirty_minutes, daily=_daily):
    return MarketData(tmp_path / "market", downloader=daily, info_downloader=lambda s: {},
                      quote_downloader=lambda s: {}, intraday_downloader=intraday)


def test_a_month_of_thirty_minute_closes(tmp_path):
    calls = []

    def intraday(symbol, interval, period):
        calls.append((symbol, interval, period))
        return _thirty_minutes(symbol, interval, period)

    md = _market(tmp_path, intraday)
    line = md.month_line("brk.b")
    assert line["symbol"] == "BRK-B" and line["interval"] == "30m"
    assert calls == [("BRK-B", "30m", "1mo")]
    assert line["from"] == "2026-11-02 09:30" and line["to"] == "2026-12-01 15:30"      # one calendar month
    assert len(line["closes"]) == 22 * 13 and line["closes"][-1] > line["closes"][0]
    md.month_line("BRK-B")
    assert len(calls) == 1                                                  # the half-hour cache answers
    path = md.cache_dir / "intraday" / "BRK-B_30m.json"
    os.utime(path, (time.time() - MONTH_LINE["ttl"] - 5,) * 2)
    md.month_line("BRK-B")
    assert len(calls) == 2                                                  # older than 30 minutes: asked again


def test_daily_closes_when_yahoo_has_no_intraday_prices_and_it_says_so(tmp_path):
    md = _market(tmp_path, intraday=lambda *a: pd.DataFrame())
    line = md.month_line("TTWO")
    assert line["interval"] == "1d" and line["from"] == "2026-11-02" and line["to"] == "2026-12-01"
    assert len(line["closes"]) == 22


def test_no_prices_at_all_is_an_error(tmp_path):
    md = _market(tmp_path, intraday=lambda *a: pd.DataFrame(), daily=lambda s, start: pd.DataFrame())
    with pytest.raises(MarketDataError):
        md.month_line("ZZZZ")


def test_the_month_line_api(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    import shutil
    from pathlib import Path

    from fastapi.testclient import TestClient

    from trading_app.services import Workflow, default_paths
    from trading_app.services.jobs import JobManager
    from trading_app.services.live import LiveFeed
    from trading_app.web.app import create_app

    repo = Path(__file__).resolve().parents[2]
    shutil.copytree(repo / "configs/us_equities", tmp_path / "configs/us_equities")
    paths = default_paths(tmp_path)
    md = MarketData(paths.app_dir / "cache" / "market", downloader=lambda s, start: pd.DataFrame(),
                    info_downloader=lambda s: {}, quote_downloader=lambda s: {},
                    intraday_downloader=lambda s, i, p: _thirty_minutes(s, i, p) if s == "NVDA" else pd.DataFrame())
    wf = Workflow(paths, JobManager(paths.jobs_dir, cwd=tmp_path, popen=lambda *a, **k: None), market=md,
                  live=LiveFeed(md, ws_factory=lambda: None))
    client = TestClient(create_app(wf))
    body = client.get("/api/desk/spark/NVDA").json()
    assert body["interval"] == "30m" and body["closes"]
    assert client.get("/api/desk/spark/ZZZZ").status_code == 502                # neither 30-minute nor daily prices
    assert client.get("/api/desk/spark/%3Cx%3E").status_code == 400
    assert "/api/desk/spark/" in client.get("/static/mac.js").text
    assert "precio del último mes" in client.get("/mac").text
