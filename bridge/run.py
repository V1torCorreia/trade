"""Corre a "empresa" TradingAgents sobre a watchlist e, com --execute, envia ordens para a Alpaca PAPER.

    python -m bridge.run                         # analisa e mostra o plano, não envia nada
    python -m bridge.run --execute               # envia as ordens do plano (conta paper)
    python -m bridge.run --tickers NVDA --analysts market,news   # teste mais barato
    python -m bridge.run --signals NVDA=Buy,AAPL=Hold           # salta os agentes (não gasta LLM)
    python -m bridge.run --no-scout              # só watchlist + posições abertas
    python -m bridge.run --resume                # acaba a última corrida interrompida (reboot, kill)

Sem --tickers/--signals, a lista do dia é: watchlist + posições abertas + picks do scout ([scout] no config).

Cada corrida grava runs/<data>/progress.json com o universo e o sinal de cada ticker à medida que acaba.
--resume retoma a mais recente que ficou a meio: mesma data, mesmos tickers e mesmo modo (--execute ou não),
e só corre os agentes nos tickers que faltam.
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

from bridge import fallback, model_health  # noqa: E402
from bridge.broker import PaperBroker  # noqa: E402
from bridge.companies import same_company  # noqa: E402
from bridge.live import LiveStatus, live_graph_class  # noqa: E402
from bridge.progress import Progress, find_resumable  # noqa: E402
from bridge.scout import ScoutConfig, scout  # noqa: E402
from bridge.sizing import RATINGS, Risk, plan_orders  # noqa: E402
from bridge.throttle import install as install_llm_throttle  # noqa: E402

install_llm_throttle()
fallback.install()

ANALYSTS = ("market", "social", "news", "fundamentals")
RUNS = ROOT / "runs"


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--tickers", help="lista separada por vírgulas; substitui a watchlist do config")
    p.add_argument("--analysts", help=f"subconjunto de {','.join(ANALYSTS)}")
    p.add_argument("--signals", help="SYM=Rating,...: usa estes ratings em vez de correr os agentes")
    p.add_argument("--execute", action="store_true", help="envia as ordens para a conta PAPER")
    p.add_argument("--force", action="store_true", help="permite executar segunda vez no mesmo dia")
    p.add_argument("--no-scout", action="store_true", help="não junta os tickers em tendência do scout")
    p.add_argument("--trading-day-only", action="store_true",
                   help="sai sem fazer nada se hoje a bolsa US não abriu (fim de semana, feriado)")
    p.add_argument("--resume", action="store_true",
                   help="acaba a última corrida interrompida (se houver); ignora --tickers/--analysts/--execute")
    p.add_argument("--resume-max-age", type=float, default=20, metavar="HORAS",
                   help="só retoma corridas que começaram há menos disto (omissão: 20)")
    return p.parse_args(argv)


def build_universe(watchlist: list[str], held: list[str], scouted: list[str],
                   owned: set[str] | None = None) -> list[str]:
    """Watchlist + posições abertas (para nunca ficarem sem revisão) + picks do scout, sem repetidos.

    De cada empresa só entra uma classe de ações (GOOG/GOOGL): a que está em carteira (`owned`,
    por omissão `held`), no lugar da outra. Se as duas estiverem em carteira, entram as duas,
    para nenhuma posição ficar sem revisão.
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
            raise SystemExit(f"rating inválido {rating!r}; usa um de {', '.join(RATINGS)}")
        out[sym.strip().upper()] = rating
    return out


def analyse(tickers, trade_date, analysts, portfolio, ta_overrides, run_dir, live: LiveStatus,
            progress: Progress) -> dict[str, str]:
    # Importado aqui para que --signals não precise de carregar o LangGraph.
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.portfolio import PortfolioContext

    config = DEFAULT_CONFIG.copy()
    config.update(ta_overrides)
    # debug=True faz o grafo correr em stream, que é o que alimenta o dashboard;
    # o que o modo debug imprime vai para runs/<data>/transcripts/<TICKER>.txt.
    ta = live_graph_class()(selected_analysts=analysts, config=config, debug=True)
    ta.on_step = live.on_step
    context = PortfolioContext.model_validate(portfolio)
    transcripts = run_dir / "transcripts"
    transcripts.mkdir(exist_ok=True)

    signals = {}
    for i, ticker in enumerate(tickers, 1):
        if ticker in progress.signals:
            signals[ticker] = progress.signals[ticker]
            print(f"[{i}/{len(tickers)}] {ticker}: já analisado antes da interrupção -> {signals[ticker]}", flush=True)
            live.restore_ticker(ticker, signals[ticker])
            continue
        print(f"[{i}/{len(tickers)}] {ticker}: a correr os agentes...", flush=True)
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
    # Sem isto o SIGTERM (systemctl stop, shutdown) mata o processo sem passar pelo finally/except,
    # e o dashboard ficava a mostrar a corrida "a analisar" para sempre.
    raise SystemExit("interrompida por SIGTERM (systemctl stop ou shutdown); retoma com --resume")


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
        raise SystemExit(f"analistas desconhecidos: {bad}")
    signals = parse_signals(args.signals) if args.signals else None
    if signals is None and not tickers:
        raise SystemExit("watchlist vazia: define watchlist no config.toml ou usa --tickers")

    if args.trading_day_only and not PaperBroker().is_trading_day(date.today()):
        print(f"{date.today()}: a bolsa US não abriu hoje; nada a fazer.")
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
    """Acaba a última corrida por acabar: mesma data, universo, analistas e modo."""
    prog = find_resumable(RUNS, args.resume_max_age)
    if prog is None:
        print(f"Nada para retomar (nenhuma corrida a meio nas últimas {args.resume_max_age:g} h).")
        return 0
    if prog.is_alive():
        print(f"A corrida de {prog.date} ainda está a correr (pid {prog.data.get('pid')}); nada a fazer.")
        return 1
    missing = prog.pending()
    print(f"A retomar a corrida de {prog.date} (modo {prog.data['mode']}, começou {prog.data['started']}): "
          f"{len(prog.signals)}/{len(prog.tickers)} tickers já feitos, faltam {', '.join(missing) or 'nenhum'}.")
    args.execute = prog.data["mode"] == "execute"
    args.tickers = None
    run_dir = RUNS / prog.date
    live = LiveStatus(RUNS / "live.json", prog.data["mode"], prog.tickers, prog.data["analysts"], date=prog.date)
    live.event("system", f"retomada a corrida de {prog.date}: {len(prog.signals)}/{len(prog.tickers)} já feitos")
    return _guarded(live, lambda: run(args, cfg, risk, prog.tickers, prog.data["analysts"], None, prog.date,
                                      run_dir, live, resumed=prog))


def run_scout(broker, scout_cfg, exclude, ta_overrides, run_dir, live: LiveStatus) -> list[dict]:
    """Corre o scout; se falhar, a corrida segue só com a watchlist."""
    live.phase("scouting", "scout: a procurar os tickers em tendência")

    def log(msg: str) -> None:
        print(msg, flush=True)
        live.event("scout", msg)

    try:
        result = scout(broker.trading, scout_cfg, exclude, ta_overrides, log=log)
    except Exception as exc:
        traceback.print_exc()
        live.event("error", f"scout falhou ({type(exc).__name__}: {exc}); segue só com a watchlist")
        return []
    (run_dir / "scout.json").write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False),
                                        encoding="utf-8")
    for p in result.picks:
        print(f"scout: + {p['symbol']}  {p['reason']}")
        live.event("scout", f"escolhido ({result.method}): {p['reason']}", write=False, symbol=p["symbol"])
    live.write()
    return result.picks


def check_models(ta_overrides: dict, live: LiveStatus) -> None:
    """Antes de gastar a corrida: modelos do OpenRouter retirados ou com data de retirada (dashboard + ntfy)."""
    from tradingagents.default_config import DEFAULT_CONFIG

    live.phase("models", "a confirmar os modelos no catálogo do OpenRouter")
    try:
        problems = model_health.check({**DEFAULT_CONFIG, **ta_overrides})
    except Exception as exc:  # catálogo em baixo, rede: a corrida segue como está
        print(f"verificação dos modelos falhou ({type(exc).__name__}: {exc})", flush=True)
        live.event("error", f"verificação dos modelos falhou ({type(exc).__name__}: {exc})")
        return
    for p in problems:
        print(p.text, flush=True)
        live.event("error" if p.gone else "note", p.text, write=False)
    live.write()


def run(args, cfg, risk, tickers, analysts, signals, trade_date, run_dir, live: LiveStatus,
        resumed: Progress | None = None) -> int:
    if signals is None:
        check_models(cfg.get("tradingagents", {}), live)
    live.phase("account", "a ler a conta Alpaca paper")
    broker = PaperBroker()
    equity, cash, holdings, portfolio = broker.snapshot()
    print(f"Conta PAPER: equity {equity:,.2f} USD | cash {cash:,.2f} USD | {len(holdings)} posições")

    # Com a watchlist do config (sem --tickers nem --signals) junta as posições abertas e o scout.
    # Ao retomar, o universo é o que ficou gravado (o scout não volta a correr).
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
            print(f"{sym}: mesma empresa que {twin}; só {twin} é analisado")
            live.event("note", f"{sym} fica de fora: mesma empresa que {twin}", write=False, symbol=sym)
        live.set_tickers(tickers)
        if universe["held"]:
            print("Posições abertas fora da watchlist (também analisadas):", ", ".join(universe["held"]))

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

    live.phase("planning", "a calcular o plano de ordens")
    plan = plan_orders(equity, cash, holdings, signals, risk)
    print("\nSinais:", ", ".join(f"{s}={r}" for s, r in signals.items()))
    for note in plan.notes:
        print("  nota:", note)
        live.event("note", note, write=False)
    print("\nPlano de ordens:" if plan.orders else "\nPlano de ordens: nenhuma")
    for o in plan.orders:
        size = "tudo" if o.close_all else (f"{o.qty:g} un." if o.qty else f"{o.notional:,.2f} USD")
        print(f"  {o.side.upper():4} {o.symbol:6} {size:>14}  (~{o.notional:,.2f} USD, {o.reason})")
        live.event("order", f"plano: {o.side.upper()} {o.symbol} {size} (~{o.notional:,.2f} USD, {o.reason})",
                   write=False, symbol=o.symbol)

    record = {"date": trade_date, "time": datetime.now().isoformat(timespec="seconds"),
              "mode": live.data["mode"], "analysts": analysts, "universe": universe,
              "equity": equity, "cash": cash, "signals": signals, "plan": plan.to_dict(),
              "risk": risk.__dict__, "executed": False}
    (run_dir / "plan.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    if progress is not None:
        progress.mark_finished()  # daqui em diante já não há nada a retomar (o executed.json evita repetir ordens)

    if not args.execute:
        print("\nDry-run: nenhuma ordem enviada. Usa --execute para enviar para a conta paper.")
        live.event("system", "dry-run: nenhuma ordem enviada", write=False)
        return 0

    marker = run_dir / "executed.json"
    if marker.exists() and not args.force:
        print(f"\nJá foram enviadas ordens hoje ({marker}). Usa --force para repetir.")
        live.event("error", "já foram enviadas ordens hoje; nada enviado (usa --force)", write=False)
        return 1
    live.phase("executing", "a enviar ordens para a Alpaca paper")
    if not broker.market_open():
        print("\nMercado fechado: as ordens ficam em fila para a próxima abertura.")
        live.event("system", "mercado fechado: ordens em fila para a próxima abertura", write=False)

    results = []
    for o in plan.orders:
        try:
            if broker.has_open_order(o.symbol):
                results.append({"symbol": o.symbol, "status": "skipped: já há uma ordem aberta"})
            else:
                sent = broker.submit(o)
                results.append({"symbol": o.symbol, "side": o.side, "id": str(sent.id),
                                "status": str(getattr(sent.status, "value", sent.status))})
        except Exception as exc:  # uma ordem falhada não trava as outras
            results.append({"symbol": o.symbol, "side": o.side, "status": f"error: {exc}"})
        print("  ", results[-1])
        live.event("order", f"{o.side.upper()} {o.symbol}: {results[-1]['status']}", symbol=o.symbol)

    record.update(executed=True, results=results)
    marker.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
