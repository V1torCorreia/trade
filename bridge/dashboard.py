"""Local dashboard for the "firm": live run, signals, orders and portfolio vs SPY.

    python -m bridge.dashboard            # opens http://127.0.0.1:8787
    python -m bridge.dashboard --port 9000 --no-browser

Listens on 127.0.0.1 only: the account data never leaves your computer.
Reads runs/ (written by bridge.run) and the Alpaca paper API. Read-only, it never sends orders.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import webbrowser
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv

from bridge.benchmark import adjusted_spy, daily_exposure, trading_day
from bridge.live import run_is_dead

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "runs"
PAGE = Path(__file__).with_name("dashboard.html")
ICON = Path(__file__).with_name("favicon.ico")
load_dotenv(ROOT / ".env")

STATIC_TYPES = {".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                ".md": "text/plain; charset=utf-8"}


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def live_status() -> dict:
    """live.json, but a "running" run whose process has died (reboot, kill -9) becomes "interrupted"."""
    data = read_json(RUNS / "live.json") or {"status": "idle"}
    if data.get("status") != "running" or not run_is_dead(data):
        return data
    data.update(status="interrupted", phase="interrupted", current=None,
                error="The run stopped halfway: its process no longer exists (machine reboot or killed). "
                      "The tickers already analysed are saved; resume with: python -m bridge.run --resume")
    for t in data.get("tickers", []):
        if t.get("status") == "running":
            t["status"] = "interrupted"
    return data


def runs_index() -> list[dict]:
    out = []
    if not RUNS.is_dir():
        return out
    for day in sorted((p for p in RUNS.iterdir() if p.is_dir()), reverse=True):
        plan, executed = read_json(day / "plan.json"), read_json(day / "executed.json")
        if not plan and not executed:
            continue
        reports_dir, transcripts_dir = day / "reports", day / "transcripts"
        reports = {p.name: f"/files/{day.name}/reports/{p.name}/complete_report.html"
                   for p in sorted(reports_dir.glob("*")) if (p / "complete_report.html").is_file()}
        transcripts = {p.stem: f"/files/{day.name}/transcripts/{p.name}"
                       for p in sorted(transcripts_dir.glob("*.txt"))}
        out.append({"date": day.name, "plan": plan, "executed": executed,
                    "reports": reports, "transcripts": transcripts})
    return out


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _v(x):
    return getattr(x, "value", x)


def _iso(x):
    return x.isoformat() if x is not None else None


class AccountCache:
    """Asks Alpaca at most once every TTL seconds, so several tabs don't use up the rate limit."""

    TTL = 20

    def __init__(self):
        self._lock = threading.Lock()
        self._at = 0.0
        self._data = None
        self._broker = None

    def get(self, refresh: bool = False) -> dict:
        with self._lock:
            if refresh or self._data is None or time.time() - self._at > self.TTL:
                try:
                    self._data = self._fetch()
                except SystemExit as exc:  # missing keys
                    self._data = {"error": str(exc)}
                except Exception as exc:
                    self._data = {"error": f"{type(exc).__name__}: {exc}"}
                self._at = time.time()
            return self._data

    def _fetch(self) -> dict:
        from alpaca.common.enums import Sort
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest, GetPortfolioHistoryRequest

        from bridge.broker import PaperBroker

        if self._broker is None:
            self._broker = PaperBroker()
        t, d = self._broker.trading, self._broker.data

        acct = t.get_account()
        clock = t.get_clock()
        positions = t.get_all_positions()
        orders = t.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.ALL, limit=50))
        hist = t.get_portfolio_history(GetPortfolioHistoryRequest(period="3M", timeframe="1D"))

        history = [
            {"t": trading_day(datetime.fromtimestamp(ts, UTC)), "equity": eq}
            for ts, eq in zip(hist.timestamp or [], hist.equity or [], strict=False)
            if eq  # new accounts have zeros before the first deposit
        ]
        spy, benchmark = [], []
        if history:
            start = datetime.fromisoformat(history[0]["t"]).replace(tzinfo=UTC) - timedelta(days=5)
            bars = d.get_stock_bars(StockBarsRequest(symbol_or_symbols="SPY", timeframe=TimeFrame.Day,
                                                     start=start, feed=DataFeed.IEX))
            spy = [{"t": b.timestamp.date().isoformat(), "c": b.close} for b in bars.data.get("SPY", [])]
            # Every fill since the start of the history, to know how much was invested each day.
            fills, after = [], start
            while True:
                page = t.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.CLOSED, limit=500,
                                                            direction=Sort.ASC, after=after))
                fills += [{"t": trading_day(o.filled_at), "side": str(_v(o.side)), "qty": _f(o.filled_qty),
                           "price": _f(o.filled_avg_price)} for o in page if o.filled_at and _f(o.filled_qty)]
                if len(page) < 500:
                    break
                after = page[-1].submitted_at
            benchmark = adjusted_spy(history, spy, daily_exposure(history, fills, _f(acct.cash)))

        return {
            "fetched": datetime.now().isoformat(timespec="seconds"),
            "account": {"equity": _f(acct.equity), "last_equity": _f(acct.last_equity),
                        "cash": _f(acct.cash), "buying_power": _f(acct.buying_power),
                        "currency": acct.currency or "USD", "status": str(_v(acct.status))},
            "clock": {"is_open": clock.is_open, "next_open": _iso(clock.next_open),
                      "next_close": _iso(clock.next_close)},
            "positions": [
                {"symbol": p.symbol, "qty": _f(p.qty), "avg_entry_price": _f(p.avg_entry_price),
                 "current_price": _f(p.current_price), "market_value": _f(p.market_value),
                 "unrealized_pl": _f(p.unrealized_pl), "unrealized_plpc": _f(p.unrealized_plpc),
                 "change_today": _f(p.change_today)}
                for p in positions
            ],
            "orders": [
                {"id": str(o.id), "symbol": o.symbol, "side": str(_v(o.side)), "type": str(_v(o.type)),
                 "qty": _f(o.qty), "notional": _f(o.notional), "filled_qty": _f(o.filled_qty),
                 "filled_avg_price": _f(o.filled_avg_price), "status": str(_v(o.status)),
                 "submitted_at": _iso(o.submitted_at), "filled_at": _iso(o.filled_at)}
                for o in orders
            ],
            "history": history,
            "spy": spy,
            "benchmark": benchmark,
        }


ACCOUNT = AccountCache()


class Handler(BaseHTTPRequestHandler):
    server_version = "trade-dashboard"

    def log_message(self, *args):  # quiet: the dashboard polls
        pass

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data) -> None:
        self._send(HTTPStatus.OK, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        url = urlparse(self.path)
        path = unquote(url.path)
        if path in ("/", "/index.html"):
            return self._send(HTTPStatus.OK, PAGE.read_bytes(), "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(HTTPStatus.OK, ICON.read_bytes(), "image/x-icon")
        if path == "/api/live":
            return self._json(live_status())
        if path == "/api/runs":
            return self._json(runs_index())
        if path == "/api/account":
            return self._json(ACCOUNT.get(refresh="refresh" in parse_qs(url.query)))
        if path.startswith("/files/"):
            return self._file(path.removeprefix("/files/"))
        self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

    def _file(self, rel: str) -> None:
        base = RUNS.resolve()
        target = (base / rel).resolve()
        if base not in target.parents or target.suffix not in STATIC_TYPES or not target.is_file():
            return self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
        self._send(HTTPStatus.OK, target.read_bytes(), STATIC_TYPES[target.suffix])


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    RUNS.mkdir(exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"Dashboard at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
