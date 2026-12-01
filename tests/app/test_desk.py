"""The Mac desk: live prices, per-stock positions, daily recommendations, the app bundle.

No network: the live stream is a fake WebSocket and prices come from a fake Yahoo.
"""
from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("pdfplumber")

from trading_app.services import Workflow, default_paths  # noqa: E402
from trading_app.services.jobs import JobManager  # noqa: E402
from trading_app.services.live import LiveFeed  # noqa: E402
from trading_app.services.market import MarketData, normalize_symbol  # noqa: E402
from trading_app.services.recommendations import Recommender  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
BUYS = (REPO / "tests/fixtures/monitoring/confirmation_buys.pdf").read_bytes()


def _bars(n=900, seed=3, drift=0.0005):
    closes = 100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(drift, 0.02, n)))
    idx = pd.bdate_range(end=pd.Timestamp("2026-11-30"), periods=n)
    return pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e6}, index=idx)


class FakeWS:
    """Stands in for yfinance.WebSocket: subscribe, then listen pushes queued messages."""

    def __init__(self):
        self.subscribed, self.queue, self.closed = [], [], False
        self.ready = threading.Event()

    def subscribe(self, symbols):
        self.subscribed.append(list(symbols))

    def listen(self, handler):
        self.ready.set()
        for msg in self.queue:
            handler(msg)
        while not self.closed:
            time.sleep(0.01)

    def close(self):
        self.closed = True


@pytest.fixture
def wf(tmp_path):
    shutil.copytree(REPO / "configs/us_equities", tmp_path / "configs/us_equities")
    paths = default_paths(tmp_path)
    quotes = {"AAPL": 260.0, "BRK-B": 480.0, "NVDA": 170.0, "^GSPC": 7400.0}
    md = MarketData(paths.app_dir / "cache" / "market", downloader=lambda s, start: _bars(seed=len(s)),
                    info_downloader=lambda s: {},
                    quote_downloader=lambda s: {} if s not in quotes else {
                        "price": quotes[s], "prev_close": quotes[s] / 1.01, "change_pct": 1.0,
                        "as_of": "2026-12-01T14:50:00-05:00"})
    ws = FakeWS()
    w = Workflow(paths, JobManager(paths.jobs_dir, cwd=tmp_path, popen=lambda *a, **k: None), market=md,
                 live=LiveFeed(md, ws_factory=lambda: ws))
    w.fake_ws = ws
    return w


# ---------------------------------------------------------------------------
# Live prices
# ---------------------------------------------------------------------------

def test_streamed_ticks_win_and_quiet_symbols_fall_back_to_quotes(wf):
    wf.fake_ws.queue = [{"id": "AAPL", "price": 262.5, "change": 2.5, "change_percent": 0.96,
                         "time": "1796154415000", "market_hours": 1}]
    snap = wf.live.snapshot(["AAPL", "^GSPC"])                     # starts the stream
    assert wf.fake_ws.ready.wait(2)
    for _ in range(100):
        if wf.live.status()["ticks"]:
            break
        time.sleep(0.01)
    snap = wf.live.snapshot(["AAPL", "^GSPC"])
    assert snap["AAPL"]["source"] == "live" and snap["AAPL"]["price"] == 262.5 and snap["AAPL"]["market_open"]
    assert snap["^GSPC"]["source"].startswith("5-minute quote") and snap["^GSPC"]["price"] == 7400.0
    assert ["AAPL", "^GSPC"] in [sorted(x) for x in wf.fake_ws.subscribed]
    wf.fake_ws.close()


def test_an_old_tick_is_not_called_live(wf):
    clock = [1000.0]
    feed = LiveFeed(wf.market, ws_factory=lambda: FakeWS(), clock=lambda: clock[0])
    feed.handle({"id": "AAPL", "price": 1.0, "time": "0"})
    clock[0] += 16 * 60
    assert feed.snapshot(["AAPL"])["AAPL"]["source"].startswith("5-minute quote")


def test_currencies_are_valid_symbols():
    assert normalize_symbol("mxn=x") == "MXN=X" and normalize_symbol("EURUSD=X") == "EURUSD=X"


# ---------------------------------------------------------------------------
# Portafolio: one row per stock
# ---------------------------------------------------------------------------

def test_positions_add_up_lots_per_stock(wf):
    wf.portfolio.import_files([("b.pdf", BUYS)])
    view = wf.portfolio.view()
    d = wf.portfolio.positions(view, {"AAPL": {"price": 260.0, "change": 2.6, "change_pct": 1.0, "source": "live"},
                                      "NVDA": {"price": 170.0}, "BRK.B": {}})
    by = {r["symbol"]: r for r in d["rows"]}
    assert by["AAPL"]["shares"] == pytest.approx(2.4) and by["AAPL"]["value"] == pytest.approx(624.0)
    assert by["AAPL"]["pl"] == pytest.approx(624.0 - 600.24) and by["AAPL"]["day_change"] == pytest.approx(2.6 * 2.4)
    assert by["BRK.B"]["value"] is None and d["totals"]["unpriced"] == 1
    assert d["rows"][0]["symbol"] == "AAPL"                                 # biggest position first
    assert sum(r["weight_pct"] for r in d["rows"] if r["weight_pct"]) == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# Recomendaciones
# ---------------------------------------------------------------------------

def test_runs_once_per_new_york_close_and_catches_up_a_missed_one(wf):
    rec = wf.recommender
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    assert not rec.due(datetime(2026, 12, 1, 15, 59, tzinfo=ny))              # market open: never mid-session
    assert rec.due(datetime(2026, 12, 1, 16, 25, tzinfo=ny))                  # closed, no run yet
    assert rec.due(datetime(2026, 12, 5, 17, 0, tzinfo=ny))                   # Saturday: Friday's close missed
    rec.dir.mkdir(parents=True, exist_ok=True)
    (rec.dir / "latest.json").write_text(json.dumps({"generated_at": "2026-12-01T21:30:00Z"}))  # 4:30 pm NY
    assert not rec.due(datetime(2026, 12, 1, 18, 0, tzinfo=ny))               # done for today's close
    assert not rec.due(datetime(2026, 12, 2, 8, 0, tzinfo=ny))                # next morning: still covered
    assert rec.due(datetime(2026, 12, 3, 7, 0, tzinfo=ny))                    # Dec 2 missed (Mac off): catch up
    assert not rec.due(datetime(2026, 12, 3, 11, 0, tzinfo=ny))               # ...but not once the market opens
    (rec.dir / "latest.json").write_text(json.dumps({"generated_at": "2026-12-03T12:00:00Z"}))  # 7 am catch-up
    assert not rec.due(datetime(2026, 12, 3, 9, 0, tzinfo=ny))
    assert rec.due(datetime(2026, 12, 3, 16, 30, tzinfo=ny))                  # that day's own close is new
    assert rec.due(datetime(2026, 12, 3, 12, 0) .replace(hour=17))            # naive times are New York times


def test_one_run_at_a_time_across_processes(wf):
    from trading_app.services.recommendations import _exclusive, last_close

    lock = wf.recommender.dir / ".run.lock"
    with _exclusive(lock) as first, _exclusive(lock) as second:               # flock: a second open is refused
        assert first and not second
        with pytest.raises(RuntimeError, match="another Finance Bull process"):
            wf.recommender.run(reason="test")
    assert not wf.recommender.running
    wf.recommender.dir.mkdir(parents=True, exist_ok=True)
    (wf.recommender.dir / "latest.json").write_text(json.dumps({"generated_at": "2099-01-01T00:00:00Z"}))
    assert wf.recommender.run(reason="test", if_due=True) is None             # nothing due: no work done
    marker = wf.recommender.dir / ".running"
    marker.write_text(json.dumps({"pid": 999999}))                            # a crashed run's leftover
    assert not wf.recommender.busy()
    import os

    marker.write_text(json.dumps({"pid": os.getppid()}))                      # a live process
    assert wf.recommender.busy()
    assert last_close(datetime(2026, 12, 7, 8, 0)).isoformat() == "2026-12-04"  # Monday morning -> Friday


def test_losing_lots_become_sell_candidates_and_winners_do_not(wf, monkeypatch):
    import trading_app.services.portfolio as pmod

    wf.portfolio.import_files([("b.pdf", BUYS)])
    real = pmod.stock_outlook

    def fake(bars, key, commission_rate):
        o = real(bars, key=key, commission_rate=commission_rate)
        o["last_close"] = {"NVDA": 120.0, "AAPL": 300.0}.get(key, o["last_close"])    # NVDA -33%, AAPL +20%
        return o

    monkeypatch.setattr(pmod, "stock_outlook", fake)
    r = Recommender(wf).run(reason="test")
    sells = {x["symbol"]: x for x in r["sells"]}
    assert "NVDA" in sells and "AAPL" not in sells
    assert sells["NVDA"]["pl_pct"] < -15 and sells["NVDA"]["order"]["side"] == "sell"
    assert sells["NVDA"]["strength"] in ("sell", "review") and sells["NVDA"]["reasons"]
    assert json.loads((wf.recommender.dir / "latest.json").read_text())["session"] == r["session"]


def test_buy_candidates_come_from_the_ranking_and_skip_what_you_own(wf):
    wf.portfolio.import_files([("b.pdf", BUYS)])
    out = wf.paths.ranking_csv
    out.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"rank": [1, 2, 3], "ticker": ["NVDA", "MSFT", "XOM"], "company_name": ["Nvidia", "Microsoft", "Exxon"],
                  "final_score": [70, 65, 60], "eligible_for_allocation": [True, True, False],
                  "sector": ["Tech", "Tech", "Energy"]}).to_csv(out, index=False)
    r = Recommender(wf).run(reason="test")
    assert [b["symbol"] for b in r["buys"]] == ["MSFT"]                   # NVDA owned, XOM not eligible
    b = r["buys"][0]
    assert b["order"]["side"] == "buy" and b["order"]["limit"] < b["price"]
    assert r["ranking"]["exists"] is True


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------

@pytest.fixture
def client(wf):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    from trading_app.web.app import create_app

    return TestClient(create_app(wf))


def test_desk_page_and_apis(client, wf):
    page = client.get("/mac").text
    for needle in ("Portafolio", "Bolsa", "Recomendaciones", "/static/mac.js", "no envía órdenes"):
        assert needle in page
    wf.portfolio.import_files([("b.pdf", BUYS)])
    d = client.get("/api/live/portfolio").json()
    assert {r["symbol"] for r in d["rows"]} == {"AAPL", "BRK.B", "NVDA"}
    m = client.get("/api/live/market").json()
    groups = {r["symbol"]: r["group"] for r in m["rows"]}
    assert groups["^GSPC"] == "index" and groups["AAPL"] == "owned" and "feed" in m
    recs = client.get("/api/recommendations").json()
    assert recs["latest"] is None and "state" in recs["daily_task"]
    assert client.post("/api/recommendations/run").status_code == 202
    wf.fake_ws.close()


# ---------------------------------------------------------------------------
# The .app bundle
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "darwin", reason="builds a macOS app")
def test_the_app_bundle_launches_this_project(tmp_path):
    import plistlib

    from trading_app.mac_bundle import build

    app = build(tmp_path, python=Path(sys.executable), root=REPO)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleName"] == "Finance Bull" and info["CFBundleExecutable"] == "FinanceBull"
    launcher = (app / "Contents/MacOS/FinanceBull")
    text = launcher.read_text()
    assert "-m trading_app.desktop" in text and str(REPO) in text and launcher.stat().st_mode & 0o111
