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

**When it runs.** Once for every New York close (4:20 pm New York time on
weekdays). A close that was missed -- the Mac was asleep or off, or the app
closed -- is caught up at the next chance, but never while the market is
open, since mid-session prices would mix into a run meant for the close.
Only one run happens at a time, even across processes (the app and the
macOS daily task, see ``trading_app.daily_task``).
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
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
OPEN_ET = (9, 30)                # from the open until CLOSE_ET no catch-up run starts
RANKING_MAX_AGE_DAYS = 30


def _new_york() -> timezone:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/New_York")
    except Exception:  # noqa: BLE001 - zoneinfo without tz data: fall back to UTC-5
        return timezone(timedelta(hours=-5))


def _new_york_now() -> datetime:
    return datetime.now(_new_york())


def _in_new_york(dt: datetime) -> datetime:
    return dt.replace(tzinfo=_new_york()) if dt.tzinfo is None else dt.astimezone(_new_york())


def last_close(now: datetime) -> date:
    """The latest weekday whose close (CLOSE_ET, New York time) has passed at ``now``."""
    now = _in_new_york(now)
    d = now.date()
    if d.weekday() < 5 and (now.hour, now.minute) >= CLOSE_ET:
        return d
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def market_open(now: datetime) -> bool:
    now = _in_new_york(now)
    return now.weekday() < 5 and OPEN_ET <= (now.hour, now.minute) < CLOSE_ET


def covered_close(run: Optional[Dict[str, Any]]) -> Optional[date]:
    """The close a saved run was computed after."""
    if not run:
        return None
    try:
        when = datetime.strptime(run["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return last_close(when)
    except (KeyError, TypeError, ValueError):
        pass
    try:
        return date.fromisoformat(run["run_date_ny"])
    except (KeyError, TypeError, ValueError):
        return None


def _read_latest(directory: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads((directory / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def due_in(directory: Path, now: Optional[datetime] = None) -> bool:
    """A close has no run yet, and the market is not open (cheap: reads one file)."""
    now = _in_new_york(now) if now else _new_york_now()
    if market_open(now):
        return False
    covered = covered_close(_read_latest(directory))
    return covered is None or covered < last_close(now)


@contextmanager
def _exclusive(path: Path):
    """A lock held across processes for the duration of the block; yields False if someone else has it."""
    try:
        import fcntl
    except ImportError:  # not POSIX: in-process lock only
        yield True
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class Recommender:
    def __init__(self, workflow) -> None:
        self.wf = workflow
        self.dir = workflow.paths.app_dir / "recommendations"
        self._lock = threading.Lock()
        self.running = False

    # ------------------------------------------------------------- results
    def latest(self) -> Optional[Dict[str, Any]]:
        return _read_latest(self.dir)

    def due(self, now: Optional[datetime] = None) -> bool:
        """A New York close has no run yet and the market is not open (see the module notes)."""
        return due_in(self.dir, now)

    def busy(self) -> bool:
        """A run is in progress here or in another Finance Bull process."""
        if self.running:
            return True
        try:
            pid = int(json.loads((self.dir / ".running").read_text(encoding="utf-8"))["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return pid != os.getpid() and _pid_alive(pid)

    # ----------------------------------------------------------------- run
    def run(self, *, reason: str = "manual", if_due: bool = False) -> Optional[Dict[str, Any]]:
        """Compute and save a run. With ``if_due``, only if one is due (checked under the lock): else None."""
        with self._lock:
            if self.running:
                raise RuntimeError("a recommendation run is already in progress")
            self.running = True
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with _exclusive(self.dir / ".run.lock") as mine:
                if not mine:
                    raise RuntimeError("a recommendation run is already in progress in another Finance Bull process")
                if if_due and not self.due():
                    return None
                marker = self.dir / ".running"
                marker.write_text(json.dumps({"pid": os.getpid(), "reason": reason}), encoding="utf-8")
                started = time.time()
                try:
                    result = self._compute()
                    result.update(reason=reason, seconds=round(time.time() - started, 1))
                    text = json.dumps(result, default=_json_default)
                    (self.dir / f"{result['session']}.json").write_text(text, encoding="utf-8")
                    (self.dir / "latest.json").write_text(text, encoding="utf-8")
                    return result
                finally:
                    marker.unlink(missing_ok=True)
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
            "for_session": _next_weekday(last_close(now_ny)).isoformat(),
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
    """Checks every few minutes whether a close is missing its run (the app does this while open)."""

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
                if self.rec.due() and not self.rec.busy():
                    logger.info("market closed: computing the next session's recommendations")
                    self.rec.run(reason="after the close", if_due=True)
            except RuntimeError as exc:                     # the other process got there first
                logger.info("daily recommendations: %s", exc)
            except Exception as exc:  # noqa: BLE001 - try again at the next check
                logger.warning("daily recommendations failed: %s", exc)
            time.sleep(self.every)


def main(argv=None) -> int:
    """``python -m trading_app.services.recommendations``: one run now (for a scheduled job)."""
    import argparse

    from ..services import Workflow, default_paths

    p = argparse.ArgumentParser(description="Compute the next session's buy and sell candidates.")
    p.add_argument("--root", default=str(Path.cwd()))
    p.add_argument("--if-due", action="store_true",
                   help="only if a New York close has no run yet and the market is not open")
    args = p.parse_args(argv)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    paths = default_paths(Path(args.root))
    if args.if_due and not due_in(paths.app_dir / "recommendations"):
        print(f"{stamp} not due: the last close already has its run, or the market is open")
        return 0
    try:
        from dotenv import load_dotenv

        load_dotenv(Path(args.root) / ".env")
    except ImportError:
        pass
    from trading_common.secrets import load_secrets

    load_secrets()
    rec = Recommender(Workflow(paths))
    try:
        r = rec.run(reason="scheduled" if args.if_due else "command line", if_due=args.if_due)
    except RuntimeError as exc:
        print(f"{stamp} skipped: {exc}")
        return 0
    if r is None:
        print(f"{stamp} not due: another process just ran it")
        return 0
    print(f"{stamp} session {r['session']}: {len(r['sells'])} sell candidate(s), "
          f"{sum(1 for b in r['buys'] if not b['skip'])} buy candidate(s) in {r['seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
