"""FastAPI application: a JSON API under ``/api`` and a server-rendered dashboard.

It is a local, single-user app. It binds to 127.0.0.1 (see :mod:`trading_app.cli`),
and two guards stop other websites from driving it through your browser:
requests must carry a localhost ``Host`` header (DNS rebinding), and any form
post or API write must come from this same origin (cross-site requests).
Nothing here places orders or accepts broker credentials.
"""
from __future__ import annotations

import importlib.util
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..services import (
    STRATEGIES, WATCHLIST_MAX, InvalidRequest, JobConflict, MarketDataError, PortfolioError, Workflow,
    safe_init_holdings, status,
)
from ..services.jobs import Job, selection_progress
from ..services.market import QUOTE_TTL, clean, normalize_symbol
from ..services.outlook import SHORT_TERM_VOL, STYLES

_HORIZON_NAMES = {"1W": "1 week", "2W": "2 weeks", "1M": "1 month", "3M": "3 months", "6M": "6 months",
                  "1Y": "1 year"}

HERE = Path(__file__).resolve().parent
LOCAL_HOSTS = ["127.0.0.1", "localhost", "testserver"]
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(workflow: Optional[Workflow] = None) -> FastAPI:
    wf = workflow or Workflow()
    app = FastAPI(title="Trading app", version=_version(), docs_url="/api/docs", redoc_url=None,
                  description="Local API over selection, allocation, broker options and the monitor. "
                              "Research output only; no orders are placed.")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters.update(money=_money, pct=_pct, num=_num, short=status.short_name, usd=_usd, price=_price,
                                 qty=_qty)
    app.state.workflow = wf

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.method in _UNSAFE:
            origin = request.headers.get("origin") or request.headers.get("referer")
            if origin and urlparse(origin).hostname != request.url.hostname:
                return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        return await call_next(request)

    def page(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        ctx.setdefault("msg", request.query_params.get("msg"))
        ctx.setdefault("error", request.query_params.get("error"))
        return templates.TemplateResponse(request, name, {"active": name.split(".")[0], **ctx})

    def back(url: str, *, msg: Optional[str] = None, error: Optional[str] = None) -> RedirectResponse:
        q = f"?msg={quote(msg)}" if msg else (f"?error={quote(error)}" if error else "")
        return RedirectResponse(url + q, status_code=303)

    def started(action, failure_url: str) -> RedirectResponse:
        try:
            job: Job = action()
        except (InvalidRequest, JobConflict, ValueError) as exc:
            return back(failure_url, error=str(exc))
        return RedirectResponse(f"/jobs/{job.id}", status_code=303)

    # ------------------------------------------------------------------ pages
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        now = datetime.now()
        return page(request, "dashboard.html", d=wf.dashboard(), today=f"{now.day} {now:%B %Y}")

    @app.get("/portfolio", response_class=HTMLResponse)
    def portfolio(request: Request):
        pf = wf.portfolio
        view = pf.view()
        rows = pf.rows(view, pf.quotes(view, live=False))     # cached prices only: the page renders at once
        styles = pf.styles(view)
        for r in rows:
            r.update(styles.get(r["symbol"], {}) if r["status"] == "OPEN" else {})
        running = wf.jobs.running("selection")

        def spans(style):
            return [(d, _HORIZON_NAMES[lb]) for d, lb in STYLES[style]["horizons"].items()]

        return page(request, "portfolio.html", view=view, rows=rows, summary=pf.summary(view, rows),
                    open_short=[r for r in rows if r["status"] == "OPEN" and r.get("style") == "short"],
                    open_long=[r for r in rows if r["status"] == "OPEN" and r.get("style") != "short"],
                    closed=[r for r in rows if r["status"] != "OPEN"],
                    horizons_short=spans("short"), horizons_long=spans("long"), short_vol=SHORT_TERM_VOL,
                    last_import=pf.last_import(), holdings_csv=wf.settings.holdings_csv,
                    analysis=wf.my_stocks_analysis(), my_tickers=wf.my_tickers(), running_selection=running)

    @app.post("/portfolio/import")
    async def portfolio_import(files: List[UploadFile] = File(...), next: str = Form("/portfolio")):
        target = next if next in ("/", "/portfolio") else "/portfolio"
        batch = [(f.filename or "upload.pdf", await f.read()) for f in files if f is not None]
        try:
            result = wf.portfolio.import_files(batch)
        except PortfolioError as exc:
            return back(target, error=str(exc))
        if result.failed and not result.added and not result.duplicates:
            return back(target, error=result.message())
        return back(target, msg=result.message())

    @app.post("/portfolio/clear")
    def portfolio_clear():
        backup = wf.portfolio.clear()
        return back("/portfolio", msg=f"Trade history cleared; the previous file was kept as {backup.name}"
                    if backup else "Nothing to clear")

    @app.post("/portfolio/use-as-holdings")
    def portfolio_holdings():
        try:
            n = wf.portfolio.write_holdings(wf.paths.resolve(wf.settings.holdings_csv))
        except PortfolioError as exc:
            return back("/portfolio", error=str(exc))
        return back("/portfolio", msg=f"Holdings file now lists your {n} open lot(s) (the old file was backed up); "
                                      "the monitor reads it with broker option B")

    @app.get("/portfolio/operations.csv")
    def portfolio_operations_csv():
        pf = wf.portfolio
        view = pf.view()
        outlooks = pf.outlooks(view)
        body = pf.operations_csv(pf.rows(view, pf.quotes(view), outlooks, pf.exit_plans(view, outlooks),
                                         pf.prognoses(view, outlooks)))
        return _csv(body, f"portfolio_operations_{date.today():%Y%m%d}.csv")

    @app.get("/portfolio/executions.csv")
    def portfolio_executions_csv():
        return _csv(wf.portfolio.executions_csv(), f"trade_executions_{date.today():%Y%m%d}.csv")

    @app.get("/mac", response_class=HTMLResponse)
    def mac_desk(request: Request):
        """The Mac app's window: Portafolio, Bolsa and Recomendaciones, refreshed every 10 seconds."""
        return page(request, "mac.html", refresh_seconds=10)

    @app.get("/selection", response_class=HTMLResponse)
    def selection(request: Request):
        return page(request, "selection.html", ranking=status.ranking_info(wf.paths),
                    rows=status.top_ranking(wf.paths, 25), running=wf.jobs.running("selection"),
                    my_tickers=wf.my_tickers())

    @app.post("/selection/run")
    def selection_run(mode: str = Form("full"), limit: int = Form(50)):
        return started(lambda: wf.start_selection(mode, limit if mode == "sample" else None), "/selection")

    @app.get("/allocation", response_class=HTMLResponse)
    def allocation(request: Request, strategy: Optional[str] = None):
        plans = status.plan_infos(wf.paths)
        chosen = strategy if strategy in STRATEGIES else (plans[0].strategy if plans else None)
        return page(request, "allocation.html", plans=plans, chosen=chosen, strategies=STRATEGIES,
                    rows=status.plan_rows(wf.paths, chosen) if chosen else [],
                    summary=status.allocation_summary(wf.paths), ranking=status.ranking_info(wf.paths),
                    running=wf.jobs.running("allocation"))

    @app.post("/allocation/run")
    def allocation_run(amount: str = Form(...), strategy: str = Form(""), offline: Optional[str] = Form(None)):
        return started(lambda: wf.start_allocation(amount, strategy or None, offline=bool(offline)),
                       "/allocation")

    @app.get("/broker", response_class=HTMLResponse)
    def broker(request: Request):
        s = wf.settings
        return page(request, "broker.html", broker=status.broker_status(wf.paths, s),
                    holdings=status.holdings_rows(wf.paths, s), settings=s)

    @app.post("/broker/option")
    def broker_option(option: str = Form(...)):
        try:
            s = wf.set_broker_option(option)
        except ValueError as exc:
            return back("/broker", error=str(exc))
        return back("/broker", msg=f"Broker option {s.broker_option} selected")

    @app.post("/broker/init")
    def broker_init():
        try:
            return back("/broker", msg=safe_init_holdings(wf))
        except InvalidRequest as exc:
            return back("/broker", error=str(exc))

    @app.post("/broker/upload")
    async def broker_upload(file: UploadFile = File(...)):
        try:
            dest = wf.replace_holdings(await file.read())
        except InvalidRequest as exc:
            return back("/broker", error=str(exc))
        return back("/broker", msg=f"Holdings replaced ({dest.name}); the previous file was backed up")

    @app.get("/monitor", response_class=HTMLResponse)
    def monitor(request: Request):
        return page(request, "monitor.html", view=status.latest_monitor(wf.paths, wf.jobs),
                    settings=wf.settings, plans=status.plan_infos(wf.paths),
                    ranking=status.ranking_info(wf.paths), running=wf.jobs.running("monitor"),
                    chronos=importlib.util.find_spec("chronos") is not None)

    @app.post("/monitor/run")
    async def monitor_run(option: str = Form(""), target: str = Form(""), cash: str = Form("0"),
                          forecast: str = Form("bootstrap"), refresh: Optional[str] = Form(None),
                          file: Optional[UploadFile] = File(None)):
        try:
            upload = None
            if file is not None and file.filename:
                upload = wf.save_upload(file.filename, await file.read())
            cash_v = float(cash or 0)
        except (InvalidRequest, ValueError) as exc:
            return back("/monitor", error=str(exc))
        return started(lambda: wf.start_monitor(option=option or None, upload=upload,
                                                target_strategy=target or None, cash=cash_v,
                                                forecast=forecast, refresh_signals=bool(refresh)),
                       "/monitor")

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: str):
        job = _job_or_404(wf, job_id)
        progress = selection_progress(wf.jobs.log_text(job.id)) if job.kind == "selection" else []
        return page(request, "job.html", job=job, log=wf.jobs.log_tail(job.id, 60), progress=progress)

    # -------------------------------------------------------------------- API
    @app.get("/api/status")
    def api_status() -> Dict[str, Any]:
        d = wf.dashboard()
        mon = d["monitor"]
        return {
            "ranking": d["ranking"].__dict__,
            "plans": [p.__dict__ for p in d["plans"]],
            "broker": d["broker"],
            "monitor": None if mon is None else {"generated_at": mon.generated_at, "source": mon.source,
                                                 "actions": mon.actions, "status": mon.summary.get("status")},
            "jobs": [_job_dict(wf, j) for j in d["jobs"]],
        }

    @app.get("/api/ranking")
    def api_ranking(top: int = 25):
        return {"ranking": status.ranking_info(wf.paths).__dict__,
                "rows": status.top_ranking(wf.paths, max(1, min(int(top), 500)))}

    @app.get("/api/plans/{strategy}")
    def api_plan(strategy: str):
        if strategy not in STRATEGIES:
            raise HTTPException(404, "unknown strategy")
        return {"strategy": strategy, "rows": status.plan_rows(wf.paths, strategy)}

    @app.get("/api/broker")
    def api_broker():
        return status.broker_status(wf.paths, wf.settings)

    @app.put("/api/broker")
    def api_broker_set(body: Dict[str, str]):
        try:
            return {"selected": wf.set_broker_option(body.get("option", "")).broker_option}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/monitor/latest")
    def api_monitor_latest():
        view = status.latest_monitor(wf.paths, wf.jobs)
        if view is None:
            raise HTTPException(404, "no monitor result yet")
        return {"source": view.source, "actions": view.actions, "summary": view.summary}

    @app.get("/api/jobs")
    def api_jobs():
        return [_job_dict(wf, j) for j in wf.jobs.list(limit=50)]

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str):
        job = _job_or_404(wf, job_id)
        progress = selection_progress(wf.jobs.log_text(job.id)) if job.kind == "selection" else []
        return {**_job_dict(wf, job), "log_tail": wf.jobs.log_tail(job.id, 60), "progress": progress}

    @app.get("/api/market/watchlist")
    def api_watchlist():
        return {"symbols": wf.watchlist(), "custom": wf.settings.watchlist is not None, "max": WATCHLIST_MAX}

    @app.post("/api/market/watchlist")
    def api_watchlist_change(body: Dict[str, Any]):
        try:
            if body.get("reset"):
                wf.reset_watchlist()
            elif body.get("add"):
                wf.add_to_watchlist(str(body["add"]))
            elif body.get("remove"):
                wf.remove_from_watchlist(str(body["remove"]))
            else:
                raise InvalidRequest("send one of: add, remove, reset")
        except InvalidRequest as exc:
            raise HTTPException(400, str(exc)) from None
        return api_watchlist()

    @app.get("/api/market/chart/{symbol}")
    def api_chart(symbol: str, since: Optional[str] = None, period: Optional[str] = Query(None, alias="range")):
        try:
            start = date.fromisoformat(since) if since else None
        except ValueError:
            raise HTTPException(400, "since must be a date like 2025-02-05") from None
        try:
            return wf.market_chart(symbol, since=start, period=period)
        except InvalidRequest as exc:
            raise HTTPException(400, str(exc)) from None
        except MarketDataError as exc:
            raise HTTPException(502, str(exc)) from None

    @app.get("/api/market/sectors")
    def api_sectors(symbols: Optional[str] = None):
        try:
            return wf.market_sectors([s for s in symbols.split(",") if s.strip()] if symbols else None)
        except InvalidRequest as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/portfolio")
    def api_portfolio(live: bool = False):
        pf = wf.portfolio
        view = pf.view()
        rows = pf.rows(view, pf.quotes(view, live=live))
        return clean({"summary": pf.summary(view, rows), "operations": rows, "warnings": view.warnings})

    @app.get("/api/portfolio/quotes")
    def api_portfolio_quotes():
        """Live prices for the open positions; Yahoo is asked at most every five minutes."""
        pf = wf.portfolio
        view = pf.view()
        rows = pf.rows(view, pf.quotes(view))
        return clean({"summary": pf.summary(view, rows), "refresh_seconds": QUOTE_TTL,
                      "operations": [{k: r[k] for k in ("symbol", "buy_order", "current_price", "price_as_of",
                                                        "market_value", "pl", "return_pct")}
                                     for r in rows if r["status"] == "OPEN"]})

    @app.get("/api/portfolio/outlook")
    def api_portfolio_outlook():
        """1/3/6/12-month outlook per open stock and the best 1-month exit plan per lot."""
        pf = wf.portfolio
        view = pf.view()
        outlooks = pf.outlooks(view)
        return clean({"horizons": {style: {str(h): lb for h, lb in spec["horizons"].items()}
                                   for style, spec in STYLES.items()}, "symbols": outlooks,
                      "plans": pf.exit_plans(view, outlooks), "prognoses": pf.prognoses(view, outlooks),
                      "commission_rate": pf.commission_rate(view)})

    @app.get("/api/live/portfolio")
    def api_live_portfolio():
        return clean(wf.live_portfolio())

    @app.get("/api/live/market")
    def api_live_market():
        return clean(wf.live_market())

    @app.get("/api/desk/analysis/{symbol}")
    def api_desk_analysis(symbol: str):
        try:
            return wf.insight.analysis(_desk_symbol(symbol))
        except MarketDataError as exc:
            raise HTTPException(502, str(exc)) from None

    @app.get("/api/desk/spark/{symbol}")
    def api_desk_spark(symbol: str):
        """The latest session in 5-minute bars, for the line behind the stock's row in Portafolio."""
        try:
            return wf.market.day_line(_desk_symbol(symbol))
        except MarketDataError as exc:
            raise HTTPException(502, str(exc)) from None

    @app.get("/api/desk/news/{symbol}")
    def api_desk_news(symbol: str):
        try:
            return wf.insight.news(_desk_symbol(symbol))
        except MarketDataError as exc:
            raise HTTPException(502, str(exc)) from None

    @app.get("/api/recommendations")
    def api_recommendations():
        from ..daily_task import status as daily_task_status

        return clean({"latest": wf.recommender.latest(), "running": wf.recommender.busy(),
                      "due": wf.recommender.due(), "daily_task": daily_task_status(wf.paths.root)})

    @app.post("/api/recommendations/run", status_code=202)
    def api_recommendations_run():
        if wf.recommender.busy():
            raise HTTPException(409, "a recommendation run is already in progress")
        threading.Thread(target=lambda: wf.recommender.run(reason="requested on the page"),
                         name="recommendations", daemon=True).start()
        return {"started": True}

    @app.get("/api/portfolio/chart-data")
    def api_portfolio_chart_data():
        return wf.portfolio.chart_data()

    @app.post("/api/jobs/{kind}", status_code=202)
    def api_start(kind: str, body: Dict[str, Any]):
        actions = {
            "selection": lambda: wf.start_selection(body.get("mode", "full"), body.get("limit")),
            "allocation": lambda: wf.start_allocation(body.get("amount"), body.get("strategy"),
                                                      offline=bool(body.get("offline")),
                                                      instrument_prices=body.get("instrument_prices")),
            "monitor": lambda: wf.start_monitor(option=body.get("option"),
                                                target_strategy=body.get("target_strategy"),
                                                cash=body.get("cash") or 0.0,
                                                forecast=body.get("forecast", "bootstrap"),
                                                refresh_signals=bool(body.get("refresh_signals"))),
        }
        if kind not in actions:
            raise HTTPException(404, "unknown job kind")
        try:
            return _job_dict(wf, actions[kind]())
        except InvalidRequest as exc:
            raise HTTPException(400, str(exc)) from None
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None

    return app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _desk_symbol(raw: str) -> str:
    try:
        return normalize_symbol(raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("asset-selection")
    except PackageNotFoundError:
        return "dev"


def _csv(body: str, filename: str) -> Response:
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _job_or_404(wf: Workflow, job_id: str) -> Job:
    if not job_id.replace("-", "").isalnum():
        raise HTTPException(404, "no such job")
    job = wf.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "no such job")
    return job


def _job_dict(wf: Workflow, job: Job) -> Dict[str, Any]:
    return {"id": job.id, "kind": job.kind, "title": job.title, "state": job.state,
            "created_at": job.created_at, "finished_at": job.finished_at,
            "returncode": job.returncode, "command": job.command, "outputs": job.outputs,
            "params": job.params}


def _money(x: Any, nd: int = 2) -> str:
    if isinstance(x, Undefined):
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:,.{nd}f}"


def _pct(x: Any, nd: int = 1, signed: bool = False) -> str:
    if isinstance(x, Undefined):
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:+.{nd}f}%" if signed else f"{v:.{nd}f}%"


def _num(x: Any, nd: int = 1) -> str:
    if isinstance(x, Undefined):
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:,.{nd}f}"


def _usd(x: Any, signed: bool = False) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    sign = ("+" if v > 0 else "−" if v < 0 else "") if signed else ("−" if v < 0 else "")
    return f"{sign}${abs(v):,.2f}"


def _price(x: Any) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:,.4f}" if abs(v) < 10 else f"{v:,.2f}"


def _qty(x: Any) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:,.8f}".rstrip("0").rstrip(".") if v % 1 else f"{v:,.0f}"
