"""One stock in Bolsa (risk, outlook in words, news) and chart periods. No network: fake Yahoo throughout."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("pdfplumber")

from trading_app.services import InvalidRequest, Workflow, default_paths  # noqa: E402
from trading_app.services import status as status_mod  # noqa: E402
from trading_app.services.insight import FEED, SEARCH, explain, parse_news, risk_metrics  # noqa: E402
from trading_app.services.jobs import JobManager  # noqa: E402
from trading_app.services.live import LiveFeed  # noqa: E402
from trading_app.services.market import MarketData, MarketDataError  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
BUYS = (REPO / "tests/fixtures/monitoring/confirmation_buys.pdf").read_bytes()
NOW = time.time()


def _frame(closes, idx):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": closes, "high": closes * 1.005, "low": closes * 0.995, "close": closes,
                         "volume": 1e6}, index=idx)


def _market(n=900, seed=1):
    return np.random.default_rng(seed).normal(0.0004, 0.01, n)


def _daily(symbol: str, start=None):
    idx = pd.bdate_range(end=pd.Timestamp("2026-11-30"), periods=900)
    if symbol == "^IRX":
        return _frame(np.full(900, 4.0), idx)                               # a 4% T-bill yield
    m = _market()
    if symbol == "^GSPC":
        return _frame(5000 * np.exp(np.cumsum(m)), idx)
    noise = np.random.default_rng(len(symbol)).normal(0, 0.008, 900)
    return _frame(100 * np.exp(np.cumsum(2.0 * m + noise)), idx)              # beta 2 by construction


def _intraday(symbol, interval, period):
    days = pd.bdate_range(end=pd.Timestamp("2026-11-30"), periods=6)
    idx = pd.DatetimeIndex([d + pd.Timedelta(hours=9, minutes=30) + pd.Timedelta(minutes=5 * i)
                            for d in days for i in range(78)])
    return _frame(100 + np.sin(np.arange(len(idx)) / 9.0), idx)


@pytest.fixture
def wf(tmp_path):
    shutil.copytree(REPO / "configs/us_equities", tmp_path / "configs/us_equities")
    paths = default_paths(tmp_path)
    md = MarketData(paths.app_dir / "cache" / "market", downloader=_daily, info_downloader=lambda s: {},
                    quote_downloader=lambda s: {}, intraday_downloader=_intraday)
    w = Workflow(paths, JobManager(paths.jobs_dir, cwd=tmp_path, popen=lambda *a, **k: None), market=md,
                 live=LiveFeed(md, ws_factory=lambda: None))
    return w


# ---------------------------------------------------------------------------
# Risk statistics and the words
# ---------------------------------------------------------------------------

def test_risk_statistics_recover_a_known_beta():
    stock, market = _daily("NVDA"), _daily("^GSPC")
    r = risk_metrics(stock, market, 4.0)
    assert r["status"] == "ok" and r["risk_free_pct"] == 4.0
    assert r["beta"] == pytest.approx(2.0, abs=0.25) and 0.8 < r["correlation"] < 1.0
    assert r["var95_1d_pct"] > 0 and r["cvar95_1d_pct"] >= r["var95_1d_pct"]   # the tail is worse than its edge
    assert r["max_drawdown_pct"] < 0 and r["volatility_pct"] > 20
    assert 0 <= r["bb_width_rank"] <= 1 and r["bb_upper"] > r["bb_lower"]
    year = stock.loc[stock.index > stock.index[-1] - pd.Timedelta(days=365)]
    rets = year["close"].pct_change().dropna()
    sharpe = (rets.mean() * 252 - 0.04) / (rets.std(ddof=1) * np.sqrt(252))
    assert r["sharpe"] == pytest.approx(sharpe, rel=0.05)
    assert risk_metrics(stock.iloc[-30:], market, 4.0)["status"] == "insufficient_history"


def test_the_explanation_reads_the_numbers_and_says_what_it_is_not():
    st = {"last": 241.7, "return_1y_pct": -2.1, "trend": "mixed", "rsi14": 72.0}
    risk = {"status": "ok", "volatility_pct": 37.0, "sharpe": 0.01, "var95_1d_pct": 3.7, "cvar95_1d_pct": 5.2,
            "max_drawdown_pct": -26.5, "beta": 0.48, "benchmark_return_1y_pct": 8.5, "bb_pct_b": 0.99,
            "bb_width_rank": 0.1}
    outlook = {"status": "ok", "p_halve_1y": 0.02, "horizons": {"21": {
        "days": 21, "label": "1M", "date": "2026-12-30", "p_up": 0.61, "median": 245.0, "min": 229.0, "max": 255.0,
        "validated": True, "testable": True, "hit_rate": 0.64, "independent_windows": 40.0}}}
    text = " ".join(explain(st, risk, outlook))
    for needle in ("menos que el S&P 500", "sobrecomprada", "más angostas del año", "casi nula", "VaR 95%",
                   "26.5%", "Beta 0.48", "A 1 mes (2026-12-30), 61%", "pasó su prueba", "no una predicción segura"):
        assert needle in text, needle


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------

def _news_items():
    recent = NOW - 2 * 86400
    return [
        {"content": {"title": "Take-Two beats estimates as GTA VI sales soar", "summary": "Strong quarter.",
                     "pubDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(recent)),
                     "provider": {"displayName": "Reuters"}, "canonicalUrl": {"url": "https://example.com/a"}}},
        {"title": "Take-Two shares plunge on weak guidance", "publisher": "Barron's", "link": "https://example.com/b",
         "providerPublishTime": int(recent - 3600)},
        {"title": "Old news", "providerPublishTime": int(NOW - 20 * 86400)},              # outside the week
        {"title": "", "providerPublishTime": int(recent)},                                # no title: dropped
    ]


def test_both_yahoo_news_layouts_are_read():
    items = parse_news(_news_items())
    assert [x["publisher"] for x in items[:2]] == ["Reuters", "Barron's"] and len(items) == 3
    assert items[0]["url"] == "https://example.com/a" and items[1]["summary"] is None


def test_a_week_of_news_with_tones_cached_and_labelled(wf):
    calls = []

    def feed(symbol):
        calls.append(symbol)
        return _news_items(), FEED

    wf.insight._news = feed
    n = wf.insight.news("TTWO")
    assert n["count"] == 2 and n["source"] == FEED and not n["stale"]
    assert [x["title"][:8] for x in n["items"]] == ["Take-Two", "Take-Two"]
    if n["model"]:                                                            # VADER installed
        assert n["tones"]["positive"] + n["tones"]["negative"] + n["tones"]["neutral"] == 2
        assert {x["tone"] for x in n["items"]} <= {"positive", "negative", "neutral"}
    wf.insight.news("TTWO")
    assert calls == ["TTWO"]                                                  # served from the 30-minute cache


def test_news_falls_back_to_the_last_list_and_says_so(wf):
    wf.insight._news = lambda s: (_news_items(), SEARCH)
    assert wf.insight.news("NVDA")["source"] == SEARCH
    wf.insight._clock = lambda: NOW + 3600                                     # cache expired
    wf.insight._news = lambda s: (_ for _ in ()).throw(RuntimeError("Yahoo is down"))
    n = wf.insight.news("NVDA")
    assert n["stale"] and n["count"] >= 1
    with pytest.raises(MarketDataError, match="news unavailable"):
        wf.insight.news("AAPL")                                               # nothing saved to fall back on


# ---------------------------------------------------------------------------
# Analysis and its API
# ---------------------------------------------------------------------------

def test_analysis_of_any_symbol(wf):
    a = wf.insight.analysis("msft")
    assert a["symbol"] == "MSFT" and a["risk"]["status"] == "ok" and a["risk_free"]["pct"] == 4.0
    assert a["outlook"]["status"] == "ok" and a["outlook"]["horizons"]
    assert a["explanation"][-1].startswith("Todo esto es estadística")
    assert (wf.market.cache_dir / "outlook" / "MSFT.json").exists()            # the simulation is cached


@pytest.fixture
def client(wf):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    from trading_app.web.app import create_app

    return TestClient(create_app(wf))


def test_desk_insight_api(client, wf):
    wf.insight._news = lambda s: (_news_items(), FEED)
    assert client.get("/api/desk/analysis/AAPL").json()["risk"]["status"] == "ok"
    assert client.get("/api/desk/news/AAPL").json()["count"] == 2
    assert client.get("/api/desk/analysis/%3Cx%3E").status_code == 400
    wf.insight._news = lambda s: (_ for _ in ()).throw(RuntimeError("down"))
    assert client.get("/api/desk/news/ZZZZ").status_code == 502


# ---------------------------------------------------------------------------
# Chart periods
# ---------------------------------------------------------------------------

def test_every_chart_period(wf):
    days = {k: wf.market_chart("AAPL", period=k) for k in ("1m", "3m", "6m", "1y", "3y", "5y")}
    assert [days[k]["interval"] for k in days] == ["1d"] * 4 + ["1wk"] * 2
    assert len(days["1m"]["bars"]) < len(days["3m"]["bars"]) < len(days["1y"]["bars"])
    weekly = days["3y"]
    daily_dates = set(_daily("AAPL").index.strftime("%Y-%m-%d"))
    assert all(b["time"] in daily_dates for b in weekly["bars"])               # dated on a real session
    assert weekly["bars"][-1]["time"] == "2026-11-30" and len(weekly["bb_upper"]) == len(weekly["bars"])
    one_day = wf.market_chart("AAPL", period="1d")
    assert one_day["intraday"] and len(one_day["bars"]) == 78 and isinstance(one_day["bars"][0]["time"], int)
    assert pd.Timestamp(one_day["bars"][0]["time"], unit="s").strftime("%H:%M") == "09:30"   # exchange clock
    assert len(wf.market_chart("AAPL", period="1w")["bars"]) == 5 * 78
    with pytest.raises(InvalidRequest, match="period must be one of"):
        wf.market_chart("AAPL", period="2x")


def test_chart_period_api(client):
    assert client.get("/api/market/chart/AAPL?range=5y").json()["interval"] == "1wk"
    assert client.get("/api/market/chart/AAPL?range=2x").status_code == 400


def test_the_portfolio_charts_its_largest_holdings_first(wf):
    wf.portfolio.import_files([("b.pdf", BUYS)])
    for y in ("AAPL", "NVDA", "BRK-B"):
        wf.market.bars(y)                                                     # prices cached, as after a visit
    data = wf.portfolio.chart_data()
    view = wf.portfolio.view()
    value = {}
    for op in view.open_operations:
        y = op.symbol.replace(".", "-")
        value[y] = value.get(y, 0) + op.shares * float(wf.market.cached_bars(y)["close"].iloc[-1])
    assert data["top"] == sorted(value, key=lambda y: -value[y])[:5]


def test_company_names_lose_a_dangling_comma():
    assert status_mod.short_name("Take-Two Interactive Software,") == "Take-Two Interactive Software"   # as Yahoo sends it
    assert status_mod.short_name("NVIDIA Corporation - Common Stock") == "NVIDIA Corporation"


def test_pages_carry_the_period_and_search_controls(client, wf):
    wf.portfolio.import_files([("b.pdf", BUYS)])                             # the charts show once there are trades
    mac = client.get("/mac").text
    for needle in ("/static/fbchart.js", 'id="look-symbol"', 'id="in-ranges"', 'id="insight"', "VADER"):
        assert needle in mac, needle
    pf = client.get("/portfolio").text
    for needle in ("/static/fbchart.js", 'id="chart-search"', 'id="range-seg"', "five largest holdings"):
        assert needle in pf, needle
    assert 'id="range-seg"' in client.get("/").text
    assert client.get("/static/fbchart.js").status_code == 200
