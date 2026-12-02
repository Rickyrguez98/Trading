"""The day of prices drawn behind each Portafolio row. No network: fake Yahoo throughout."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from trading_app.services.market import DAY_LINE, DEFAULT_TZ, MarketData, MarketDataError

REPO = Path(__file__).resolve().parents[2]
SESSIONS = ["2026-11-27", "2026-11-30", "2026-12-01"]


def _five_minutes(open_at="09:30", last="12:30", tz="America/New_York"):
    """Two full sessions and the last one up to ``last`` (exchange wall clock, as Yahoo is read)."""
    def fake(symbol, interval, period):
        times = []
        for d in SESSIONS:
            t0 = pd.Timestamp(f"{d} {open_at}")
            bars = 78 if d != SESSIONS[-1] else int((pd.Timestamp(f"{d} {last}") - t0) / pd.Timedelta(minutes=5)) + 1
            times += [t0 + pd.Timedelta(minutes=5 * i) for i in range(bars)]
        closes = 100 + np.arange(len(times), dtype=float) / 10
        df = pd.DataFrame({"open": closes - 0.05, "high": closes, "low": closes, "close": closes, "volume": 1e4},
                          index=pd.DatetimeIndex(times))
        df.attrs["tz"] = tz
        return df
    return fake


def _market(tmp_path, intraday):
    return MarketData(tmp_path / "market", downloader=lambda s, start: pd.DataFrame(), info_downloader=lambda s: {},
                      quote_downloader=lambda s: {}, intraday_downloader=intraday)


def test_todays_session_up_to_now(tmp_path):
    calls = []
    fake = _five_minutes()

    def intraday(symbol, interval, period):
        calls.append((symbol, interval, period))
        return fake(symbol, interval, period)

    md = _market(tmp_path, intraday)
    now = pd.Timestamp("2026-12-01 17:33", tz="UTC")                          # 12:33 in New York
    line = md.day_line("brk.b", now=now)
    assert calls == [("BRK-B", "5m", "5d")]                                   # the 1-day chart's request
    assert line["symbol"] == "BRK-B" and line["session"] == "2026-12-01" and line["start"] == "09:30"
    assert line["today"] and line["now_minute"] == 183.0 and line["minutes"] == 390
    pts = line["points"]
    assert len(pts) == 1 + 37 and pts[0] == [0.0, pytest.approx(pts[1][1] - 0.05)]      # the open, then each close
    assert pts[1][0] == 5.0 and pts[-1][0] == 183.0                          # the bar still forming ends now
    assert line["prev_close"] == pytest.approx(100 + (2 * 78 - 1) / 10)      # the last bar of 30 Nov
    md.day_line("BRK-B", now=now)
    assert len(calls) == 1                                                    # the 5-minute cache answers
    os.utime(md.cache_dir / "intraday" / "BRK-B_5m.json", (time.time() - DAY_LINE["ttl"] - 5,) * 2)
    md.day_line("BRK-B", now=now)
    assert len(calls) == 2                                                    # older than 5 minutes: asked again


def test_before_the_open_it_is_the_last_session(tmp_path):
    line = _market(tmp_path, _five_minutes()).day_line("NVDA", now=pd.Timestamp("2026-12-02 13:00", tz="UTC"))
    assert line["session"] == "2026-12-01" and not line["today"] and line["now_minute"] is None
    assert line["points"][-1][0] == 185.0                                     # 12:30 bar, unclamped


def test_the_exchange_clock_is_kept_through_the_cache(tmp_path):
    md = _market(tmp_path, _five_minutes(open_at="08:30", last="09:00", tz="America/Mexico_City"))
    now = pd.Timestamp("2026-12-01 15:00", tz="UTC")                          # 9:00 in Mexico City
    first = md.day_line("WALMEX.MX", now=now)
    again = md.day_line("WALMEX.MX", now=now)                                 # from the cache file
    for line in (first, again):
        assert line["tz"] == "America/Mexico_City" and line["start"] == "08:30" and line["now_minute"] == 30.0


def test_bars_cached_without_a_time_zone_are_read_on_new_york_time(tmp_path):
    fake = _five_minutes()

    def no_tz(*args):
        df = fake(*args)
        df.attrs.pop("tz")
        return df

    line = _market(tmp_path, no_tz).day_line("AAPL", now=pd.Timestamp("2026-12-01 17:33", tz="UTC"))
    assert line["tz"] == DEFAULT_TZ and line["today"] and line["now_minute"] == 183.0


def test_no_intraday_prices_is_an_error(tmp_path):
    with pytest.raises(MarketDataError):
        _market(tmp_path, lambda *a: pd.DataFrame()).day_line("ZZZZ")


def test_the_day_line_api(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    from trading_app.services import Workflow, default_paths
    from trading_app.services.jobs import JobManager
    from trading_app.services.live import LiveFeed
    from trading_app.web.app import create_app

    shutil.copytree(REPO / "configs/us_equities", tmp_path / "configs/us_equities")
    paths = default_paths(tmp_path)
    fake = _five_minutes()
    md = _market(paths.app_dir / "cache", lambda s, i, p: fake(s, i, p) if s == "NVDA" else pd.DataFrame())
    wf = Workflow(paths, JobManager(paths.jobs_dir, cwd=tmp_path, popen=lambda *a, **k: None), market=md,
                  live=LiveFeed(md, ws_factory=lambda: None))
    client = TestClient(create_app(wf))
    body = client.get("/api/desk/spark/NVDA").json()
    assert body["interval"] == "5m" and body["session"] == "2026-12-01" and body["points"]
    assert client.get("/api/desk/spark/ZZZZ").status_code == 502
    assert client.get("/api/desk/spark/%3Cx%3E").status_code == 400
    assert "/api/desk/spark/" in client.get("/static/mac.js").text
    assert "precio de hoy" in client.get("/mac").text
