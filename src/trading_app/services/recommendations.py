"""Daily recommendations, computed after each US market close for the next session.

Two lists, both from this project's own data and models -- statistical
signals with their evidence, never orders (the app places none):

**Sell candidates** -- lots you hold that are losing money: at least
``LOSS_REVIEW_PCT`` below what they cost, *and* with no validated uptrend
(a trend that passed its back-test). They are ranked by how strong the case
is: a validated downtrend, or a stock whose trend rule beat holding and now
says "out", is a firmer sell signal than a loss alone ("review"). Each comes
with the plan the portfolio page computes (a limit sell price and its
chance of filling, or sell now).

**Buy candidates** -- the best-ranked stocks of your latest full selection
run that you do not own yet, each with its own outlook. A stock with a
validated downtrend, or more than a quarter of its simulated years halving,
is left out; one with a validated uptrend is marked as the stronger case.
A suggested limit buy is the lower weekly band (a dip reached in about half
of all weeks). If the ranking is older than 30 days the list says so: the
fundamentals behind it are then out of date.

The run is recorded in ``data/app/recommendations/`` (one file per session
plus ``latest.json``), so the page shows the last run instantly and history
is kept.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from . import status
from .market import BENCHMARK, MarketDataError, normalize_symbol
from .outlook import SWING_DAYS, SWING_LOOKBACK, SWING_Z, stock_outlook

logger = logging.getLogger(__name__)

LOSS_REVIEW_PCT = -15.0          # a lot at least this far below its cost is reviewed for sale
BUY_CANDIDATES = 10              # top-ranked stocks looked at for new purchases
MAX_HALVING = 0.25               # skip a buy whose simulated year halves more often than this
CLOSE_ET = (16, 20)              # run once the regular session has closed (4:20 pm New York time)
RANKING_MAX_AGE_DAYS = 30


def _new_york_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/New_York"))
    except Exception:  # noqa: BLE001 - zoneinfo without tz data: fall back to UTC-5
        return datetime.now(timezone(timedelta(hours=-5)))


class Recommender:
    def __init__(self, workflow) -> None:
        self.wf = workflow
        self.dir = workflow.paths.app_dir / "recommendations"
        self._lock = threading.Lock()
        self.running = False

    # ------------------------------------------------------------- results
    def latest(self) -> Optional[Dict[str, Any]]:
        try:
            return json.loads((self.dir / "latest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def due(self, now: Optional[datetime] = None) -> bool:
        """After today's New York close (weekdays), and no run yet for the latest session."""
        now = now or _new_york_now()
        if now.weekday() >= 5 or (now.hour, now.minute) < CLOSE_ET:
            return False
        last = self.latest()
        return not last or last.get("run_date_ny") != now.date().isoformat()

    # ----------------------------------------------------------------- run
    def run(self, *, reason: str = "manual") -> Dict[str, Any]:
        with self._lock:
            if self.running:
                raise RuntimeError("a recommendation run is already in progress")
            self.running = True
        started = time.time()
        try:
            result = self._compute()
            result.update(reason=reason, seconds=round(time.time() - started, 1))
            self.dir.mkdir(parents=True, exist_ok=True)
            text = json.dumps(result, default=_json_default)
            (self.dir / f"{result['session']}.json").write_text(text, encoding="utf-8")
            (self.dir / "latest.json").write_text(text, encoding="utf-8")
            return result
        finally:
            self.running = False

    def _compute(self) -> Dict[str, Any]:
        pf = self.wf.portfolio
        view = pf.view()
        outlooks = pf.outlooks(view)
        plans = pf.exit_plans(view, outlooks)
        prognoses = pf.prognoses(view, outlooks)
        rate = pf.commission_rate(view)
        try:
            session = self.wf.market.bars(BENCHMARK).index[-1].strftime("%Y-%m-%d")
        except MarketDataError:
            session = None
        sells = self._sell_candidates(view, outlooks, plans, prognoses, rate)
        ranking = status.ranking_info(self.wf.paths)
        buys = self._buy_candidates(set(view.open_symbols), rate)
        now_ny = _new_york_now()
        return {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "run_date_ny": now_ny.date().isoformat(), "session": session or now_ny.date().isoformat(),
            "for_session": _next_weekday(now_ny.date()).isoformat(),
            "sells": sells, "buys": buys, "holdings_reviewed": len(view.open_operations),
            "loss_review_pct": LOSS_REVIEW_PCT,
            "ranking": {"generated_at": ranking.generated_at, "age_days": ranking.age_days,
                        "stale": bool(ranking.age_days is not None and ranking.age_days > RANKING_MAX_AGE_DAYS),
                        "exists": ranking.exists},
        }

    def _sell_candidates(self, view, outlooks, plans, prognoses, rate) -> List[Dict[str, Any]]:
        out = []
        for op in view.open_operations:
            ol = outlooks.get(op.symbol) or {}
            if ol.get("status") != "ok" or not op.shares:
                continue
            key = f"{op.symbol}|{op.buy_order}"
            price = ol["last_close"]
            value = price * op.shares * (1 - rate)
            pl_pct = (value / op.cost - 1) * 100 if op.cost else 0.0
            pg = prognoses.get(key) or {}
            if pl_pct > LOSS_REVIEW_PCT or pg.get("verdict") == "wait":
                continue
            plan = plans.get(key) or {}
            trend_rule = ((ol.get("rules") or {}).get("trend") or {})
            reasons = [f"{pl_pct:+.1f}% vs what it cost you (${op.cost:,.2f} -> ${value:,.2f})"]
            strength = "review"
            if pg.get("verdict") == "fall":
                strength = "sell"
                reasons.append(f"validated downtrend ({pg.get('basis')})")
            elif ol.get("best_rule") == "trend" and not trend_rule.get("above_average", True):
                strength = "sell"
                reasons.append("its trend rule beat holding over two years and is now below the 20-day average")
            else:
                reasons.append("no trend passed its back-test, so no evidence it will recover")
            if pg.get("p_halve_1y") is not None and pg["p_halve_1y"] >= 0.25:
                reasons.append(f"{pg['p_halve_1y'] * 100:.0f}% of simulated years see it halve again")
            if pg.get("break_even_date") is None and not pg.get("in_profit"):
                reasons.append("the middle scenario does not get back to your break-even within a year")
            out.append({
                "symbol": op.symbol, "lot": op.buy_order, "shares": op.shares, "cost": op.cost, "price": price,
                "value": value, "pl": value - (op.cost or 0.0), "pl_pct": pl_pct, "strength": strength,
                "style": ol.get("style"), "reasons": reasons,
                "order": _sell_order(op, plan, price),
            })
        out.sort(key=lambda x: (x["strength"] != "sell", x["pl_pct"]))
        return out

    def _buy_candidates(self, owned: set, rate: float) -> List[Dict[str, Any]]:
        rows = status.top_ranking(self.wf.paths, 200)
        picks = []
        for row in rows:
            if len(picks) >= BUY_CANDIDATES:
                break
            if str(row.get("eligible_for_allocation")).lower() != "true":
                continue
            ticker = str(row.get("ticker") or "")
            if not ticker or ticker in owned:
                continue
            try:
                y = normalize_symbol(ticker)
                bars = self.wf.market.bars(y, start=date.today() - timedelta(days=12 * 365))
            except (ValueError, MarketDataError):
                continue
            ol = stock_outlook(bars, key=y, commission_rate=rate)
            if ol.get("status") != "ok":
                continue
            hz = list(ol["horizons"].values())
            down = [x for x in hz if x["validated"] and x["trend"] == "down"]
            up = [x for x in hz if x["validated"] and x["trend"] == "up"]
            halve = ol.get("p_halve_1y") or 0.0
            skip = ("validated downtrend" if down else
                    f"{halve * 100:.0f}% of simulated years halve" if halve > MAX_HALVING else None)
            closes = bars["close"].to_numpy(dtype=float)
            sigma = float(np.diff(np.log(closes[-(SWING_LOOKBACK + 1):])).std(ddof=1))
            limit = float(closes[-1]) * math.exp(-SWING_Z * sigma * math.sqrt(SWING_DAYS))
            longest = max(hz, key=lambda x: x["days"])
            picks.append({
                "symbol": ticker, "name": status.short_name(row.get("company_name")), "sector": row.get("sector"),
                "rank": row.get("rank"), "score": row.get("final_score"), "role": row.get("candidate_role"),
                "price": float(closes[-1]), "style": ol.get("style"), "volatility_pct": ol.get("volatility_pct"),
                "strength": "validated uptrend" if up else "ranking only (no trend proven)",
                "evidence": (f"{up[0]['label']} trend right {up[0]['hits']} of {up[0]['tests']} times" if up
                             else "no trend passed its back-test"),
                "expected": longest["median"], "expected_label": longest["label"], "expected_date": longest["date"],
                "p_halve_1y": halve, "skip": skip,
                "order": {"side": "buy", "type": "limit", "limit": limit,
                          "note": "the lower weekly band: a dip reached in about half of all weeks"},
            })
        picks.sort(key=lambda x: (x["skip"] is not None, x["strength"] != "validated uptrend",
                                  -(x["score"] or 0)))
        return picks


def _sell_order(op, plan: Dict[str, Any], price: float) -> Dict[str, Any]:
    if plan.get("plan") == "trend":
        return {"side": "sell", "type": "market", "limit": None, "shares": op.shares,
                "note": "the trend rule says be out while it stays below its 20-day average"}
    if plan.get("plan") == "sell_now" or not plan.get("limit"):
        return {"side": "sell", "type": "market", "limit": None, "shares": op.shares,
                "note": "no limit adds 0.5% over today's price"}
    return {"side": "sell", "type": "limit", "limit": plan["limit"], "shares": op.shares,
            "fill_chance": plan.get("p_fill"), "within": plan.get("horizon_label"),
            "stop": plan.get("stop"),
            "note": f"reached in about {round((plan.get('p_fill') or 0) * 100)}% of simulations within "
                    f"{plan.get('horizon_label')}"}


def _next_weekday(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5:
        n += timedelta(days=1)
    return n


def _json_default(o):
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, (date, datetime, pd.Timestamp)):
        return o.isoformat()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    raise TypeError(type(o).__name__)


class DailyScheduler:
    """Checks every few minutes whether the market has closed and today's run is missing."""

    def __init__(self, recommender: Recommender, *, every_seconds: int = 300) -> None:
        self.rec = recommender
        self.every = every_seconds
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="daily-recommendations", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                if self.rec.due() and not self.rec.running:
                    logger.info("market closed: computing tomorrow's recommendations")
                    self.rec.run(reason="after the close")
            except Exception as exc:  # noqa: BLE001 - try again at the next check
                logger.warning("daily recommendations failed: %s", exc)
            time.sleep(self.every)


def main() -> int:
    """``python -m trading_app.services.recommendations``: one run now (for a scheduled job)."""
    import argparse

    from ..services import Workflow, default_paths

    p = argparse.ArgumentParser(description="Compute the next session's buy and sell candidates.")
    p.add_argument("--root", default=str(Path.cwd()))
    p.add_argument("--if-due", action="store_true", help="only after the New York close, once per session")
    args = p.parse_args()
    try:
        from dotenv import load_dotenv

        load_dotenv(Path(args.root) / ".env")
    except ImportError:
        pass
    from trading_common.secrets import load_secrets

    load_secrets()
    rec = Recommender(Workflow(default_paths(Path(args.root))))
    if args.if_due and not rec.due():
        print("not due: the New York session has not closed yet, or today's run exists")
        return 0
    r = rec.run(reason="scheduled" if args.if_due else "command line")
    print(f"session {r['session']}: {len(r['sells'])} sell candidate(s), "
          f"{sum(1 for b in r['buys'] if not b['skip'])} buy candidate(s) in {r['seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
