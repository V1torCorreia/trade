"""Corre a "empresa" TradingAgents sobre a watchlist e, com --execute, envia ordens para a Alpaca PAPER.

    python -m bridge.run                         # analisa e mostra o plano, não envia nada
    python -m bridge.run --execute               # envia as ordens do plano (conta paper)
    python -m bridge.run --tickers NVDA --analysts market,news   # teste mais barato
    python -m bridge.run --signals NVDA=Buy,AAPL=Hold           # salta os agentes (não gasta LLM)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import tomllib
import traceback
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

from bridge.broker import PaperBroker  # noqa: E402
from bridge.live import LiveStatus, live_graph_class  # noqa: E402
from bridge.sizing import RATINGS, Risk, plan_orders  # noqa: E402

ANALYSTS = ("market", "social", "news", "fundamentals")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--tickers", help="lista separada por vírgulas; substitui a watchlist do config")
    p.add_argument("--analysts", help=f"subconjunto de {','.join(ANALYSTS)}")
    p.add_argument("--signals", help="SYM=Rating,...: usa estes ratings em vez de correr os agentes")
    p.add_argument("--execute", action="store_true", help="envia as ordens para a conta PAPER")
    p.add_argument("--force", action="store_true", help="permite executar segunda vez no mesmo dia")
    return p.parse_args(argv)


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


def analyse(tickers, trade_date, analysts, portfolio, ta_overrides, run_dir, live: LiveStatus) -> dict[str, str]:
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
            signal = "ERROR"
        live.finish_ticker(ticker, signal)
        print(f"    -> {signal}", flush=True)
        signals[ticker] = signal
    return signals


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    risk = Risk(**cfg.get("risk", {}))
    tickers = [t.upper() for t in (csv(args.tickers) if args.tickers else cfg.get("watchlist", []))]
    analysts = csv(args.analysts) if args.analysts else cfg.get("analysts", list(ANALYSTS))
    if bad := [a for a in analysts if a not in ANALYSTS]:
        raise SystemExit(f"analistas desconhecidos: {bad}")
    signals = parse_signals(args.signals) if args.signals else None
    if signals is None and not tickers:
        raise SystemExit("watchlist vazia: define watchlist no config.toml ou usa --tickers")

    trade_date = date.today().isoformat()
    run_dir = ROOT / "runs" / trade_date
    run_dir.mkdir(parents=True, exist_ok=True)
    mode = "signals" if signals else ("execute" if args.execute else "dry-run")
    live = LiveStatus(ROOT / "runs" / "live.json", mode, list(signals or tickers), analysts)
    try:
        code = run(args, cfg, risk, tickers, analysts, signals, trade_date, run_dir, live)
    except BaseException as exc:
        live.finish("error", f"{type(exc).__name__}: {exc}")
        raise
    live.finish("done")
    return code


def run(args, cfg, risk, tickers, analysts, signals, trade_date, run_dir, live: LiveStatus) -> int:
    live.phase("account", "a ler a conta Alpaca paper")
    broker = PaperBroker()
    equity, cash, holdings, portfolio = broker.snapshot()
    print(f"Conta PAPER: equity {equity:,.2f} USD | cash {cash:,.2f} USD | {len(holdings)} posições")

    if signals is None:
        live.phase("analysing")
        signals = analyse(tickers, trade_date, analysts, portfolio, cfg.get("tradingagents", {}), run_dir, live)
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
                   write=False)

    record = {"date": trade_date, "time": datetime.now().isoformat(timespec="seconds"),
              "mode": live.data["mode"], "analysts": analysts,
              "equity": equity, "cash": cash, "signals": signals, "plan": plan.to_dict(),
              "risk": risk.__dict__, "executed": False}
    (run_dir / "plan.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")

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
        live.event("order", f"{o.side.upper()} {o.symbol}: {results[-1]['status']}")

    record.update(executed=True, results=results)
    marker.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
