"""One stock in the desk's Bolsa tab: risk statistics, the model's outlook in plain Spanish, a week of news.

Everything is computed from data the app already fetches, and each figure
says where it comes from:

* **Risk statistics** over the last year of daily closes: return,
  annualised volatility, Sharpe and Sortino ratios (against the 13-week
  US Treasury bill yield, Yahoo ``^IRX``), maximum drawdown and the Calmar
  ratio, one-day value at risk and expected shortfall (95%, historical),
  beta, correlation and Jensen's alpha against the S&P 500 (CAPM), and the
  Bollinger position (%B) and band width.
* **Outlook**: the same simulation the portfolio uses (2,000 bootstrapped
  price paths with the trend shrunk by how reliable it is, back-tested
  walk-forward), turned into a few sentences. It is statistics about past
  prices, never a promise and not financial advice.
* **News**: Yahoo Finance headlines of the last seven days, each scored with
  VADER, the tone model the stock selection uses. Headlines are shown as
  published (in English); the summary counts tones, it does not rewrite them.
  The stock's own news feed is asked first; when Yahoo refuses it, Yahoo's
  search (articles tagged with the ticker) is used, and the page says which.
"""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .market import BENCHMARK, MarketDataError, bollinger, clean, normalize_symbol, stats

logger = logging.getLogger(__name__)

RISK_FREE = "^IRX"               # 13-week US Treasury bill yield, in percent
YEAR_DAYS = 365
NEWS_DAYS = 7
NEWS_TTL = 30 * 60               # Yahoo news is fetched at most every 30 minutes per symbol
HORIZON_ES = {5: "1 semana", 10: "2 semanas", 21: "1 mes", 63: "3 meses", 126: "6 meses", 252: "1 año"}


# ---------------------------------------------------------------------------
# Risk statistics
# ---------------------------------------------------------------------------

def _year(df: pd.DataFrame) -> pd.DataFrame:
    return df.loc[df.index > df.index[-1] - pd.Timedelta(days=YEAR_DAYS)]


def risk_metrics(df: pd.DataFrame, benchmark: Optional[pd.DataFrame], rf_pct: Optional[float]) -> Dict[str, Any]:
    """Last-year risk and return statistics from daily closes (simple returns, 252 days a year)."""
    w = _year(df)
    r = w["close"].pct_change().dropna()
    if len(r) < 60:
        return {"status": "insufficient_history", "days": int(len(r))}
    rf = (rf_pct or 0.0) / 100.0
    mean_a = float(r.mean() * 252)
    vol_a = float(r.std(ddof=1) * math.sqrt(252))
    downside = float(np.sqrt(np.mean(np.minimum(r.to_numpy() - rf / 252, 0.0) ** 2)) * math.sqrt(252))
    close = w["close"]
    total = float(close.iloc[-1] / close.iloc[0] - 1)
    mdd = float((close / close.cummax() - 1).min())
    q = float(np.percentile(r, 5))
    out: Dict[str, Any] = {
        "status": "ok", "days": int(len(r)),
        "risk_free_pct": rf_pct,
        "return_1y_pct": total * 100,
        "volatility_pct": vol_a * 100,
        "sharpe": (mean_a - rf) / vol_a if vol_a > 0 else None,
        "sortino": (mean_a - rf) / downside if downside > 0 else None,
        "max_drawdown_pct": mdd * 100,
        "calmar": total / abs(mdd) if mdd < 0 else None,
        "var95_1d_pct": -q * 100,
        "cvar95_1d_pct": float(-r[r <= q].mean() * 100),
        "up_days_pct": float((r > 0).mean() * 100),
        "beta": None, "correlation": None, "alpha_pct": None, "benchmark_return_1y_pct": None,
    }
    if benchmark is not None and len(benchmark):
        b = benchmark["close"].pct_change().dropna()
        both = pd.concat([r.rename("s"), b.rename("m")], axis=1, join="inner").dropna()
        if len(both) >= 60 and both["m"].var(ddof=1) > 0:
            beta = float(both["s"].cov(both["m"]) / both["m"].var(ddof=1))
            bw = _year(benchmark)["close"]
            out.update(
                beta=beta, correlation=float(both["s"].corr(both["m"])),
                # Jensen's alpha: what the stock earned beyond what CAPM expects for its beta.
                alpha_pct=((both["s"].mean() * 252 - rf) - beta * (both["m"].mean() * 252 - rf)) * 100,
                benchmark_return_1y_pct=float(bw.iloc[-1] / bw.iloc[0] - 1) * 100 if len(bw) > 1 else None)
    up, mid, low = bollinger(df["close"])
    width = ((up - low) / mid).reindex(w.index).dropna()
    last, u, lo = float(close.iloc[-1]), float(up.iloc[-1]), float(low.iloc[-1])
    if not (math.isnan(u) or math.isnan(lo)) and u > lo:
        out.update(bb_upper=u, bb_lower=lo, bb_mid=float(mid.iloc[-1]), bb_pct_b=(last - lo) / (u - lo),
                   bb_width_pct=float(width.iloc[-1] * 100),
                   # Where today's width sits in the year: low = a squeeze (quiet before a bigger move).
                   bb_width_rank=float((width <= width.iloc[-1]).mean()))
    return out


# ---------------------------------------------------------------------------
# The outlook in words
# ---------------------------------------------------------------------------

def _money(v: Optional[float]) -> str:
    if v is None:
        return "—"
    return f"${v:,.4f}" if abs(v) < 10 else f"${v:,.2f}"


def _pct(v: Optional[float], nd: int = 1, signed: bool = True) -> str:
    if v is None:
        return "—"
    return f"{v:+.{nd}f}%" if signed else f"{v:.{nd}f}%"


def explain(st: Dict[str, Any], risk: Dict[str, Any], outlook: Optional[Dict[str, Any]]) -> List[str]:
    """A few plain-Spanish paragraphs: where it stands, how risky it is, what the model expects."""
    paras: List[str] = []
    # -- where it stands
    bits = [f"Cotiza en {_money(st.get('last'))}"]
    if st.get("return_1y_pct") is not None:
        line = f"en el último año {'subió' if st['return_1y_pct'] >= 0 else 'bajó'} {_pct(abs(st['return_1y_pct']), 1, False)}"
        bench = risk.get("benchmark_return_1y_pct")
        if bench is not None:
            line += f" ({'más' if st['return_1y_pct'] > bench else 'menos'} que el S&P 500, {_pct(bench)})"
        bits.append(line)
    sentence = ", ".join(bits) + "."
    trend = {"up": "alcista (precio y promedio de 50 días arriba del de 200)",
             "down": "bajista (precio y promedio de 50 días debajo del de 200)",
             "mixed": "mixta (los promedios de 50 y 200 días no coinciden)"}.get(st.get("trend") or "")
    if trend:
        sentence += f" La tendencia de los promedios móviles es {trend}."
    rsi = st.get("rsi14")
    if rsi is not None:
        zone = ("sobrecomprada: subió rápido y a veces se toma un respiro" if rsi >= 70 else
                "sobrevendida: bajó rápido y a veces rebota" if rsi <= 30 else "en zona neutral")
        sentence += f" RSI {rsi:.0f}, {zone}."
    pb = risk.get("bb_pct_b")
    if pb is not None:
        where = ("por encima de su banda de Bollinger superior" if pb > 1 else
                 "cerca de su banda superior" if pb >= 0.8 else
                 "por debajo de su banda inferior" if pb < 0 else
                 "cerca de su banda inferior" if pb <= 0.2 else "a media banda")
        sentence += f" Está {where} (%B {pb:.2f})"
        rank = risk.get("bb_width_rank")
        sentence += ("; las bandas están de las más angostas del año, algo que suele anteceder un movimiento "
                     "fuerte, sin decir hacia dónde." if rank is not None and rank <= 0.15 else ".")
    paras.append(sentence)

    # -- how risky
    if risk.get("status") == "ok":
        vol = risk["volatility_pct"]
        level = "alta" if vol >= 45 else "media" if vol >= 25 else "baja"
        s = f"Riesgo: se mueve {vol:.0f}% al año (volatilidad {level})."
        sh = risk.get("sharpe")
        if sh is not None:
            verdict = ("muy buena" if sh >= 2 else "buena" if sh >= 1 else "aceptable" if sh >= 0.5
                       else "casi nula: apenas pagó el riesgo que tomó" if sh >= 0
                       else "negativa: rindió menos que un bono del Tesoro")
            s += f" Sharpe {sh:.2f}, una relación rendimiento/riesgo {verdict} en el año."
        s += (f" Uno de cada 20 días pierde {_pct(risk['var95_1d_pct'], 1, False)} o más (VaR 95%), y en esos "
              f"días pierde {_pct(risk['cvar95_1d_pct'], 1, False)} en promedio. Su peor caída en el año, de un "
              f"máximo a un mínimo, fue de {_pct(abs(risk['max_drawdown_pct']), 1, False)}.")
        beta = risk.get("beta")
        if beta is not None:
            s += (f" Beta {beta:.2f}: cuando el S&P 500 se mueve 1%, ella se mueve en promedio {abs(beta):.2f}%"
                  + (" en sentido contrario." if beta < 0 else "."))
        paras.append(s)

    # -- what the model expects
    if outlook and outlook.get("status") == "ok":
        hz = outlook.get("horizons") or {}
        rows = [hz[k] for k in sorted(hz, key=int)]
        pick = next((x for x in rows if x.get("validated")), None) or (hz.get("21") or (rows[0] if rows else None))
        if pick:
            label = HORIZON_ES.get(int(pick["days"]), pick.get("label", ""))
            s = (f"Modelo: simula 2,000 caminos posibles del precio a partir de su propio historial. "
                 f"A {label} ({pick['date']}), {pick['p_up'] * 100:.0f}% de los caminos terminan arriba de hoy; "
                 f"el escenario medio es {_money(pick['median'])}, y en el camino el punto más bajo promedio es "
                 f"{_money(pick['min'])} y el más alto {_money(pick['max'])}.")
            if pick.get("validated"):
                s += (f" Esta tendencia pasó su prueba con datos pasados: acertó {pick['hit_rate'] * 100:.0f}% de las "
                      f"veces en {pick['independent_windows']:.0f} periodos independientes.")
            elif pick.get("testable"):
                s += (" La tendencia no pasó su prueba con datos pasados, así que tómala como sin dirección clara: "
                      "el rango importa más que el escenario medio.")
            else:
                s += " No hay historia suficiente para probar esa tendencia: tómala como sin dirección clara."
            ph = outlook.get("p_halve_1y")
            if ph is not None:
                s += f" Años simulados en que llega a perder la mitad: {ph * 100:.0f}%."
            paras.append(s)
    elif outlook and outlook.get("status") == "insufficient_history":
        paras.append("Modelo: no hay suficiente historia de precios para simular esta acción.")
    paras.append("Todo esto es estadística sobre precios pasados, no una predicción segura ni asesoría financiera.")
    return paras


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------

FEED = "Yahoo Finance · noticias de la acción"
SEARCH = "Yahoo Finance · búsqueda de artículos sobre la acción (su canal de noticias no respondió)"


def _yahoo_news(symbol: str) -> Tuple[List[Dict[str, Any]], str]:
    """The stock's news feed; Yahoo's search when the feed is refused. Returns (items, source label)."""
    import yfinance as yf

    from .market import _PACER, _YF_LOCK

    try:
        with _YF_LOCK:
            _PACER.acquire()
            return list(yf.Ticker(symbol).get_news(count=40, tab="news") or []), FEED
    except Exception as exc:  # noqa: BLE001 - try the search endpoint, and say so
        logger.info("news feed refused for %s (%s): using Yahoo search", symbol, exc)
    with _YF_LOCK:
        _PACER.acquire()
        found = list(yf.Search(symbol, news_count=40, max_results=1).news or [])
    return [x for x in found if not x.get("relatedTickers") or symbol in x["relatedTickers"]], SEARCH


def _when(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    try:
        if isinstance(raw, (int, float)):
            return datetime.fromtimestamp(float(raw), tz=timezone.utc)
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None


def parse_news(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Yahoo's two news layouts (yfinance >= 0.2.50 nests them under ``content``) to one shape."""
    out = []
    for item in raw:
        c = item.get("content") if isinstance(item.get("content"), dict) else item
        title = (c.get("title") or "").strip()
        when = _when(c.get("pubDate") or c.get("displayTime") or c.get("providerPublishTime"))
        if not title or when is None:
            continue
        url = ((c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url")
               or c.get("link"))
        out.append({"title": title, "summary": (c.get("summary") or c.get("description") or "").strip() or None,
                    "publisher": (c.get("provider") or {}).get("displayName") or c.get("publisher"),
                    "url": url if isinstance(url, str) and url.startswith("http") else None,
                    "published": when.strftime("%Y-%m-%dT%H:%M:%SZ")})
    return out


def _tone_model():
    try:
        from asset_selection.sentiment.sentiment_model import get_sentiment_model

        return get_sentiment_model("vader")
    except Exception as exc:  # noqa: BLE001 - without the model, headlines are shown without a tone
        logger.info("news tone unavailable: %s", exc)
        return None


def _label(compound: float) -> str:
    return "positive" if compound >= 0.05 else "negative" if compound <= -0.05 else "neutral"


class Insight:
    def __init__(self, workflow, *,
                 news_downloader: Optional[Callable[[str], Tuple[List[Dict[str, Any]], str]]] = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.wf = workflow
        self._news = news_downloader or _yahoo_news
        self._clock = clock
        self._tone = None

    # ---------------------------------------------------------- analysis
    def risk_free(self) -> Optional[Dict[str, Any]]:
        try:
            bars = self.wf.market.bars(RISK_FREE)
        except MarketDataError as exc:
            logger.info("risk-free rate unavailable: %s", exc)
            return None
        return {"pct": float(bars["close"].iloc[-1]), "as_of": bars.index[-1].strftime("%Y-%m-%d"),
                "source": "bono del Tesoro de EE.UU. a 13 semanas (^IRX)"}

    def analysis(self, symbol: str) -> Dict[str, Any]:
        symbol = normalize_symbol(symbol)
        pf = self.wf.portfolio
        bars = pf._long_bars(symbol)
        try:
            bench = self.wf.market.bars(BENCHMARK) if symbol != BENCHMARK else bars
        except MarketDataError:
            bench = None
        rf = self.risk_free()
        st = stats(bars, _year(bars))
        risk = risk_metrics(bars, bench, rf["pct"] if rf else None)
        try:
            outlook = pf.outlook_for(symbol, pf.commission_rate(pf.view()))
        except Exception as exc:  # noqa: BLE001 - the statistics stand on their own
            logger.warning("outlook failed for %s: %s", symbol, exc)
            outlook = {"status": "error", "error": str(exc)}
        keep = ("status", "as_of", "last_close", "style", "volatility_pct", "trend_per_year_used_pct",
                "trend_t_stat", "p_halve_1y", "horizons", "error")
        return clean({"symbol": symbol, "as_of": bars.index[-1].strftime("%Y-%m-%d"), "stats": st, "risk": risk,
                      "risk_free": rf, "outlook": {k: outlook.get(k) for k in keep if k in outlook},
                      "explanation": explain(st, risk, outlook)})

    # -------------------------------------------------------------- news
    def news(self, symbol: str) -> Dict[str, Any]:
        symbol = normalize_symbol(symbol)
        path = self.wf.market.cache_dir / "news" / f"{symbol}.json"
        now = self._clock()
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        stale = False
        if cached and now - cached.get("fetched", 0) < NEWS_TTL:
            items, source = cached["items"], cached.get("source")
        else:
            try:
                raw, source = self._news(symbol)
                items = parse_news(raw)
            except Exception as exc:  # noqa: BLE001 - shown as a message, the old list if any
                if not cached:
                    raise MarketDataError(f"{symbol}: Yahoo news unavailable: {type(exc).__name__}: {exc}") from None
                items, source, stale = cached["items"], cached.get("source"), True
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"fetched": now, "items": items, "source": source}), encoding="utf-8")
        since = now - NEWS_DAYS * 86400
        week = sorted((x for x in items if (_when(x["published"]) or datetime.min.replace(tzinfo=timezone.utc))
                       .timestamp() >= since), key=lambda x: x["published"], reverse=True)
        if self._tone is None:
            self._tone = _tone_model() or False
        counts = {"positive": 0, "negative": 0, "neutral": 0}
        scores: List[float] = []
        if self._tone:
            scored = []
            for x in week:
                score = float(self._tone.score(x["title"] + ". " + (x["summary"] or "")))
                scored.append({**x, "tone": _label(score), "score": round(score, 3)})
                counts[_label(score)] += 1
                scores.append(score)
            week = scored
        avg = float(np.mean(scores)) if scores else None
        return clean({"symbol": symbol, "days": NEWS_DAYS, "items": week, "count": len(week),
                      "tones": counts if self._tone else None, "average": avg,
                      "average_tone": _label(avg) if avg is not None else None,
                      "source": source, "stale": stale, "model": "VADER" if self._tone else None})
