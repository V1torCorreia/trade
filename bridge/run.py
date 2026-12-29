"""Runs the TradingAgents "firm" over the watchlist and, with --execute, sends orders to Alpaca PAPER.

    python -m bridge.run                         # analyses and shows the plan, sends nothing
    python -m bridge.run --execute               # sends the plan's orders (paper account)
    python -m bridge.run --tickers NVDA --analysts market,news   # cheaper test
    python -m bridge.run --signals NVDA=Buy,AAPL=Hold           # skips the agents (no LLM spend)
    python -m bridge.run --no-scout              # watchlist + open positions only
    python -m bridge.run --resume                # finishes the last interrupted run (reboot, kill)

Without --tickers/--signals, the day's list is: watchlist + open positions + scout picks ([scout] in the config).

Each run writes runs/<date>/progress.json with the universe and each ticker's signal as it finishes.
--resume picks up the most recent one left halfway: same date, same tickers and same mode (--execute or not),
and only runs the agents on the missing tickers.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import signal as _signal
import sys
import tomllib
import traceback
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

from bridge import attribution, fallback, model_health  # noqa: E402
from bridge.broker import PaperBroker  # noqa: E402
from bridge.companies import same_company  # noqa: E402
from bridge.live import LiveStatus, live_graph_class  # noqa: E402
from bridge.progress import Progress, find_resumable  # noqa: E402
from bridge.scout import ScoutConfig, scout  # noqa: E402
from bridge.sizing import RATINGS, Risk, plan_orders  # noqa: E402
from bridge.throttle import install as install_llm_throttle  # noqa: E402

install_llm_throttle()
fallback.install()
attribution.install()

ANALYSTS = ("market", "social", "news", "fundamentals")
RUNS = ROOT / "runs"


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--tickers", help="comma-separated list; replaces the config watchlist")
    p.add_argument("--analysts", help=f"subset of {','.join(ANALYSTS)}")
    p.add_argument("--signals", help="SYM=Rating,...: uses these ratings instead of running the agents")
    p.add_argument("--execute", action="store_true", help="sends the orders to the PAPER account")
    p.add_argument("--force", action="store_true", help="allows executing a second time on the same day")
    p.add_argument("--no-scout", action="store_true", help="doesn't add the scout's trending tickers")
    p.add_argument("--trading-day-only", action="store_true",
                   help="exits without doing anything if the US market did not open today (weekend, holiday)")
    p.add_argument("--resume", action="store_true",
                   help="finishes the last interrupted run (if any); ignores --tickers/--analysts/--execute")
    p.add_argument("--resume-max-age", type=float, default=20, metavar="HOURS",
                   help="only resumes runs that started less than this long ago (default: 20)")
    return p.parse_args(argv)


def build_universe(watchlist: list[str], held: list[str], scouted: list[str],
                   owned: set[str] | None = None) -> list[str]:
    """Watchlist + open positions (so they are never left unreviewed) + scout picks, without repeats.

    Only one share class per company goes in (GOOG/GOOGL): the one in the portfolio (`owned`,
    `held` by default), in place of the other. If both are in the portfolio, both go in,
    so no position is left unreviewed.
    """
    owned = set(held) if owned is None else owned
    out: list[str] = []
    for sym in (*watchlist, *held, *scouted):
        if sym in out:
            continue
        twin = next((s for s in out if same_company(s, sym)), None)
        if twin is None or (twin in owned and sym in owned):
            out.append(sym)
        elif sym in owned and twin not in owned:
            out[out.index(twin)] = sym
    return out


def csv(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


def parse_signals(value: str) -> dict[str, str]:
    out = {}
    for item in csv(value):
        sym, _, rating = item.partition("=")
        rating = rating.strip().capitalize()
        if rating not in RATINGS:
            raise SystemExit(f"invalid rating {rating!r}; use one of {', '.join(RATINGS)}")
        out[sym.strip().upper()] = rating
    return out


def analyse(tickers, trade_date, analysts, portfolio, ta_overrides, run_dir, live: LiveStatus,
            progress: Progress) -> dict[str, str]:
    # Imported here so that --signals doesn't need to load LangGraph.
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.portfolio import PortfolioContext

    config = DEFAULT_CONFIG.copy()
    config.update(ta_overrides)
    # debug=True makes the graph run as a stream, which is what feeds the dashboard;
    # what debug mode prints goes to runs/<date>/transcripts/<TICKER>.txt.
    ta = live_graph_class()(selected_analysts=analysts, config=config, debug=True)
    ta.on_step = live.on_step
    context = PortfolioContext.model_validate(portfolio)
    transcripts = run_dir / "transcripts"
    transcripts.mkdir(exist_ok=True)

    signals = {}
    for i, ticker in enumerate(tickers, 1):
        if ticker in progress.signals:
            signals[ticker] = progress.signals[ticker]
            print(f"[{i}/{len(tickers)}] {ticker}: already analysed before the interruption -> {signals[ticker]}", flush=True)
            live.restore_ticker(ticker, signals[ticker])
            continue
        print(f"[{i}/{len(tickers)}] {ticker}: running the agents...", flush=True)
        live.start_ticker(ticker)
        try:
            with open(transcripts / f"{ticker}.txt", "w", encoding="utf-8") as log, \
                    contextlib.redirect_stdout(log):
                state, signal = ta.propagate(ticker, trade_date, portfolio=context)
            ta.save_reports(state, ticker, save_path=run_dir / "reports" / ticker)
        except Exception as exc:
            traceback.print_exc()
            live.event("error", f"{ticker}: {type(exc).__name__}: {exc}")
            model_health.ticker_failed(ticker, exc)
            signal = "ERROR"
        progress.record(ticker, signal)
        live.finish_ticker(ticker, signal)
        print(f"    -> {signal}", flush=True)
        signals[ticker] = signal
    return signals


def _on_sigterm(signum, frame):
    # Without this SIGTERM (systemctl stop, shutdown) kills the process without going through finally/except,
    # and the dashboard would show the run as "analysing" forever.
    raise SystemExit("interrupted by SIGTERM (systemctl stop or shutdown); resume with --resume")


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    risk = Risk(**cfg.get("risk", {}))
    _signal.signal(_signal.SIGTERM, _on_sigterm)
    if args.resume:
        return resume(args, cfg, risk)
    tickers = [t.upper() for t in (csv(args.tickers) if args.tickers else cfg.get("watchlist", []))]
    analysts = csv(args.analysts) if args.analysts else cfg.get("analysts", list(ANALYSTS))
    if bad := [a for a in analysts if a not in ANALYSTS]:
        raise SystemExit(f"unknown analysts: {bad}")
    signals = parse_signals(args.signals) if args.signals else None
    if signals is None and not tickers:
        raise SystemExit("empty watchlist: set watchlist in config.toml or use --tickers")

    if args.trading_day_only and not PaperBroker().is_trading_day(date.today()):
        print(f"{date.today()}: the US market did not open today; nothing to do.")
        return 0

    trade_date = date.today().isoformat()
    run_dir = RUNS / trade_date
    run_dir.mkdir(parents=True, exist_ok=True)
    mode = "signals" if signals else ("execute" if args.execute else "dry-run")
    live = LiveStatus(RUNS / "live.json", mode, list(signals or tickers), analysts)
    return _guarded(live, lambda: run(args, cfg, risk, tickers, analysts, signals, trade_date, run_dir, live))


def _guarded(live: LiveStatus, body) -> int:
    def on_fallback(model: str, served: str | None) -> None:
        live.event("note", fallback.describe(model, served))
        if served:
            model_health.reserve_answered(model, served)

    fallback.notify = on_fallback
    try:
        code = body()
    except BaseException as exc:
        live.finish("error", f"{type(exc).__name__}: {exc}")
        raise
    live.finish("done")
    return code


def resume(args, cfg, risk: Risk) -> int:
    """Finishes the last unfinished run: same date, universe, analysts and mode."""
    prog = find_resumable(RUNS, args.resume_max_age)
    if prog is None:
        print(f"Nothing to resume (no run left halfway in the last {args.resume_max_age:g} h).")
        return 0
    if prog.is_alive():
        print(f"The {prog.date} run is still running (pid {prog.data.get('pid')}); nothing to do.")
        return 1
    missing = prog.pending()
    print(f"Resuming the {prog.date} run (mode {prog.data['mode']}, started {prog.data['started']}): "
          f"{len(prog.signals)}/{len(prog.tickers)} tickers done, missing {', '.join(missing) or 'none'}.")
    args.execute = prog.data["mode"] == "execute"
    args.tickers = None
    run_dir = RUNS / prog.date
    live = LiveStatus(RUNS / "live.json", prog.data["mode"], prog.tickers, prog.data["analysts"], date=prog.date)
    live.event("system", f"resumed the {prog.date} run: {len(prog.signals)}/{len(prog.tickers)} already done")
    return _guarded(live, lambda: run(args, cfg, risk, prog.tickers, prog.data["analysts"], None, prog.date,
                                      run_dir, live, resumed=prog))


def run_scout(broker, scout_cfg, exclude, ta_overrides, run_dir, live: LiveStatus) -> list[dict]:
    """Runs the scout; if it fails, the run goes on with the watchlist only."""
    live.phase("scouting", "scout: looking for trending tickers")

    def log(msg: str) -> None:
        print(msg, flush=True)
        live.event("scout", msg)

    try:
        result = scout(broker.trading, scout_cfg, exclude, ta_overrides, log=log)
    except Exception as exc:
        traceback.print_exc()
        live.event("error", f"scout failed ({type(exc).__name__}: {exc}); going on with the watchlist only")
        return []
    (run_dir / "scout.json").write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False),
                                        encoding="utf-8")
    for p in result.picks:
        print(f"scout: + {p['symbol']}  {p['reason']}")
        live.event("scout", f"picked ({result.method}): {p['reason']}", write=False, symbol=p["symbol"])
    live.write()
    return result.picks


def check_models(ta_overrides: dict, live: LiveStatus) -> None:
    """Before spending the run: OpenRouter models that are retired or have a retirement date (dashboard + ntfy)."""
    from tradingagents.default_config import DEFAULT_CONFIG

    live.phase("models", "checking the models against the OpenRouter catalogue")
    try:
        problems = model_health.check({**DEFAULT_CONFIG, **ta_overrides})
    except Exception as exc:  # catalogue down, network: the run goes on as it is
        print(f"model check failed ({type(exc).__name__}: {exc})", flush=True)
        live.event("error", f"model check failed ({type(exc).__name__}: {exc})")
        return
    for p in problems:
        print(p.text, flush=True)
        live.event("error" if p.gone else "note", p.text, write=False)
    live.write()


def run(args, cfg, risk, tickers, analysts, signals, trade_date, run_dir, live: LiveStatus,
        resumed: Progress | None = None) -> int:
    if signals is None:
        check_models(cfg.get("tradingagents", {}), live)
    live.phase("account", "reading the Alpaca paper account")
    broker = PaperBroker()
    equity, cash, holdings, portfolio = broker.snapshot()
    print(f"PAPER account: equity {equity:,.2f} USD | cash {cash:,.2f} USD | {len(holdings)} positions")

    # With the config watchlist (no --tickers or --signals) it adds the open positions and the scout.
    # On resume, the universe is the saved one (the scout doesn't run again).
    universe = resumed.data["universe"] if resumed else {"watchlist": list(tickers), "held": [], "scout": []}
    if resumed is None and signals is None and not args.tickers:
        universe["held"] = [s for s in holdings if s not in tickers]
        scout_cfg = ScoutConfig(**cfg.get("scout", {}))
        if scout_cfg.enabled and not args.no_scout:
            universe["scout"] = run_scout(broker, scout_cfg, set(tickers) | set(holdings),
                                          cfg.get("tradingagents", {}), run_dir, live)
        wanted = [*tickers, *universe["held"], *(p["symbol"] for p in universe["scout"])]
        tickers = build_universe(tickers, universe["held"], [p["symbol"] for p in universe["scout"]],
                                 owned=set(holdings))
        for sym in dict.fromkeys(s for s in wanted if s not in tickers):
            twin = next(t for t in tickers if same_company(t, sym))
            print(f"{sym}: same company as {twin}; only {twin} is analysed")
            live.event("note", f"{sym} left out: same company as {twin}", write=False, symbol=sym)
        live.set_tickers(tickers)
        if universe["held"]:
            print("Open positions outside the watchlist (analysed too):", ", ".join(universe["held"]))

    progress = None
    if signals is None:
        progress = resumed or Progress.new(run_dir, trade_date, live.data["mode"], analysts, universe, tickers)
        progress.claim(resumed=resumed is not None)
        live.phase("analysing")
        signals = analyse(tickers, trade_date, analysts, portfolio, cfg.get("tradingagents", {}), run_dir, live,
                          progress)
    else:
        for sym, rating in signals.items():
            live.start_ticker(sym)
            live.finish_ticker(sym, rating)

    live.phase("planning", "computing the order plan")
    plan = plan_orders(equity, cash, holdings, signals, risk)
    print("\nSignals:", ", ".join(f"{s}={r}" for s, r in signals.items()))
    for note in plan.notes:
        print("  note:", note)
        live.event("note", note, write=False)
    print("\nOrder plan:" if plan.orders else "\nOrder plan: none")
    for o in plan.orders:
        size = "all" if o.close_all else (f"{o.qty:g} sh." if o.qty else f"{o.notional:,.2f} USD")
        print(f"  {o.side.upper():4} {o.symbol:6} {size:>14}  (~{o.notional:,.2f} USD, {o.reason})")
        live.event("order", f"plan: {o.side.upper()} {o.symbol} {size} (~{o.notional:,.2f} USD, {o.reason})",
                   write=False, symbol=o.symbol)

    record = {"date": trade_date, "time": datetime.now().isoformat(timespec="seconds"),
              "mode": live.data["mode"], "analysts": analysts, "universe": universe,
              "equity": equity, "cash": cash, "signals": signals, "plan": plan.to_dict(),
              "risk": risk.__dict__, "executed": False}
    (run_dir / "plan.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    if progress is not None:
        progress.mark_finished()  # from here on there is nothing to resume (executed.json prevents repeating orders)

    if not args.execute:
        print("\nDry-run: no orders sent. Use --execute to send them to the paper account.")
        live.event("system", "dry-run: no orders sent", write=False)
        return 0

    marker = run_dir / "executed.json"
    if marker.exists() and not args.force:
        print(f"\nOrders were already sent today ({marker}). Use --force to repeat.")
        live.event("error", "orders were already sent today; nothing sent (use --force)", write=False)
        return 1
    live.phase("executing", "sending orders to Alpaca paper")
    if not broker.market_open():
        print("\nMarket closed: the orders are queued for the next open.")
        live.event("system", "market closed: orders queued for the next open", write=False)

    results = []
    for o in plan.orders:
        try:
            if broker.has_open_order(o.symbol):
                results.append({"symbol": o.symbol, "status": "skipped: there is already an open order"})
            else:
                sent = broker.submit(o)
                results.append({"symbol": o.symbol, "side": o.side, "id": str(sent.id),
                                "status": str(getattr(sent.status, "value", sent.status))})
        except Exception as exc:  # one failed order doesn't stop the others
            results.append({"symbol": o.symbol, "side": o.side, "status": f"error: {exc}"})
        print("  ", results[-1])
        live.event("order", f"{o.side.upper()} {o.symbol}: {results[-1]['status']}", symbol=o.symbol)

    record.update(executed=True, results=results)
    marker.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
