"""Live prices: one streaming connection to Yahoo Finance for the whole app.

Yahoo pushes a message every time a subscribed symbol trades
(``wss://streamer.finance.yahoo.com``, decoded by yfinance's ``WebSocket``),
so the app keeps the latest price of each symbol in memory and the pages can
ask for it every few seconds without sending Yahoo a single extra request.
Symbols that have not traded since the stream started (an index between
ticks, the whole market outside its hours) fall back to the last 5-minute
quote, fetched at most every five minutes (:meth:`MarketData.quotes`).

The connection reconnects by itself with a growing pause (5 s up to 2 min);
if Yahoo refuses the stream entirely, the 5-minute quotes keep the pages
working and :meth:`LiveFeed.status` says so.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .market import MarketData, normalize_symbol

logger = logging.getLogger(__name__)

STALE_SECONDS = 15 * 60          # a streamed price older than this is not called live
RECONNECT = (5, 10, 30, 60, 120)


def _certificates() -> None:
    """python.org builds of Python do not trust the macOS keychain: use certifi's bundle (still verified)."""
    try:
        import certifi

        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    except ImportError:  # pragma: no cover - certifi comes with requests
        pass


class LiveFeed:
    def __init__(self, market: MarketData, *, ws_factory: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.market = market
        self._ws_factory = ws_factory or _yahoo_ws
        self._clock = clock
        self._lock = threading.Lock()
        self._wanted: set = set()
        self._ticks: Dict[str, Dict[str, Any]] = {}
        self._thread: Optional[threading.Thread] = None
        self._ws: Any = None
        self.connected = False
        self.last_error: Optional[str] = None
        self.messages = 0

    # ------------------------------------------------------------------ API
    def watch(self, symbols: Iterable[str]) -> None:
        """Make sure these symbols are streamed (starts the connection on first use)."""
        new = {normalize_symbol(s) for s in symbols} - self._wanted
        if not new:
            return
        with self._lock:
            self._wanted |= new
            ws = self._ws
        if ws is not None:
            try:
                ws.subscribe(sorted(new))
            except Exception as exc:  # noqa: BLE001 - the reconnect loop resubscribes everything
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="yahoo-live", daemon=True)
            self._thread.start()

    def snapshot(self, symbols: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Latest price per symbol: streamed if recent, else the 5-minute quote."""
        wanted = [normalize_symbol(s) for s in symbols]
        self.watch(wanted)
        now = self._clock()
        out: Dict[str, Dict[str, Any]] = {}
        missing = []
        with self._lock:
            for s in wanted:
                tick = self._ticks.get(s)
                if tick and now - tick["received"] <= STALE_SECONDS:
                    out[s] = dict(tick)
                else:
                    missing.append(s)
        if missing:
            for s, q in self.market.quotes(missing).items():
                if q.get("price") is None:
                    out[s] = {"symbol": s, "price": None, "source": "unavailable", "error": q.get("error")}
                    continue
                out[s] = {"symbol": s, "price": q["price"], "change": None if q.get("prev_close") is None
                          else q["price"] - q["prev_close"], "change_pct": q.get("change_pct"),
                          "time": q.get("as_of"), "source": "5-minute quote" + (" (last known)" if q.get("stale") else ""),
                          "market_open": None}
        return out

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {"connected": self.connected, "symbols": len(self._wanted), "ticks": len(self._ticks),
                    "messages": self.messages, "last_error": self.last_error}

    # --------------------------------------------------------------- stream
    def handle(self, message: Dict[str, Any]) -> None:
        symbol = message.get("id")
        if not symbol or message.get("price") is None:
            return
        try:
            ms = int(message.get("time") or 0)
        except (TypeError, ValueError):
            ms = 0
        tick = {
            "symbol": symbol, "price": float(message["price"]),
            "change": _float(message.get("change")), "change_pct": _float(message.get("change_percent")),
            "day_volume": _float(message.get("day_volume")),
            "time": datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat() if ms else None,
            "market_open": message.get("market_hours") == 1, "source": "live", "received": self._clock(),
        }
        with self._lock:
            self._ticks[symbol] = tick
            self.messages += 1

    def _run(self) -> None:
        attempt = 0
        while True:
            try:
                ws = self._ws_factory()
                with self._lock:
                    self._ws = ws
                    symbols = sorted(self._wanted)
                ws.subscribe(symbols)
                self.connected, attempt = True, 0
                ws.listen(self.handle)                     # returns when the connection drops
                self.last_error = self.last_error or "stream ended"
            except Exception as exc:  # noqa: BLE001 - reconnect with a pause, never crash the app
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                self.connected = False
                with self._lock:
                    ws, self._ws = self._ws, None
                try:
                    if ws is not None:
                        ws.close()
                except Exception:  # noqa: BLE001
                    pass
            pause = RECONNECT[min(attempt, len(RECONNECT) - 1)]
            attempt += 1
            logger.info("Yahoo live stream dropped (%s); reconnecting in %ds", self.last_error, pause)
            time.sleep(pause)


def _yahoo_ws():
    _certificates()
    warnings.filterwarnings("ignore", message="connect\\(\\) must be used as a context manager")
    import yfinance as yf

    return yf.WebSocket(verbose=False)


def _float(value) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


INDICES: List[Dict[str, str]] = [
    {"symbol": "^GSPC", "name": "S&P 500"},
    {"symbol": "^IXIC", "name": "Nasdaq Composite"},
    {"symbol": "^DJI", "name": "Dow Jones"},
    {"symbol": "^VIX", "name": "VIX (volatility)"},
    {"symbol": "MXN=X", "name": "USD / MXN"},
    {"symbol": "EURUSD=X", "name": "EUR / USD"},
    {"symbol": "BTC-USD", "name": "Bitcoin"},
]
