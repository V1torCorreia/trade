"""Live state of a run, written to runs/live.json for the dashboard to read."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# Stages per ticker, in the order the TradingAgents graph goes through them.
STAGES = ("market", "social", "news", "fundamentals", "research", "trader", "risk")
REPORT_KEY = {"market_report": "market", "sentiment_report": "social",
              "news_report": "news", "fundamentals_report": "fundamentals"}
FEED_SIZE = 80


def _boot_id() -> str | None:
    """Changes on every boot of the machine (Linux); tells whether there was a reboot since the run."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def _start_ticks(pid: int) -> int | None:
    """When the process started (Linux, in ticks since boot); tells a reused PID apart."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[19])  # field 22; the name in () may contain spaces
    except (OSError, ValueError, IndexError):
        return None


def process_identity() -> dict:
    """What is needed to tell, later on, whether this process is still alive."""
    pid = os.getpid()
    return {"pid": pid, "host": socket.gethostname(), "boot_id": _boot_id(), "pid_start": _start_ticks(pid)}


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":  # on Windows os.kill(pid, 0) KILLS the process
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return not ok or code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_is_dead(info: dict) -> bool | None:
    """True if the process that wrote `info` (pid/host/boot_id) no longer exists; None if it can't be told."""
    pid = info.get("pid")
    if not pid or info.get("host") != socket.gethostname():
        return None
    boot = _boot_id()
    if info.get("boot_id") and boot and info["boot_id"] != boot:
        return True  # the machine has rebooted since
    if not _pid_alive(int(pid)):
        return True
    started = info.get("pid_start")
    return started is not None and _start_ticks(int(pid)) != started  # another program with the same PID


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clip(text: str, n: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


class LiveStatus:
    def __init__(self, path: Path, mode: str, tickers: list[str], analysts: list[str], date: str | None = None):
        self.path = path
        self.analysts = analysts
        self._lock = threading.Lock()
        self._seen: set = set()
        self._last_debate: dict[str, str] = {}
        self.data = {
            "status": "running", "phase": "starting", "mode": mode,
            "date": date or datetime.now().date().isoformat(), "started": _now(), "updated": _now(),
            **process_identity(),
            "tickers": [{"symbol": t, "status": "pending", "signal": None} for t in tickers],
            "current": None, "stages": {}, "feed": [], "error": None,
        }
        self.write()

    # writing ---------------------------------------------------------------
    def write(self) -> None:
        with self._lock:
            self.data["updated"] = _now()
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            for _ in range(20):  # on Windows replace fails while the server is reading
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    time.sleep(0.05)

    def event(self, kind: str, text: str, write: bool = True, symbol: str | None = None) -> None:
        feed = self.data["feed"]
        feed.append({"t": _now(), "symbol": symbol or self.data["current"], "kind": kind, "text": _clip(text)})
        del feed[:-FEED_SIZE]
        if write:
            self.write()

    def phase(self, phase: str, note: str | None = None) -> None:
        self.data["phase"] = phase
        if note:
            self.event("system", note, write=False)
        self.write()

    def _ticker(self, symbol: str) -> dict:
        return next(t for t in self.data["tickers"] if t["symbol"] == symbol)

    def set_tickers(self, tickers: list[str]) -> None:
        """Replaces the list (after adding open positions and the scout), keeping the state of those already in it."""
        old = {t["symbol"]: t for t in self.data["tickers"]}
        self.data["tickers"] = [old.get(s) or {"symbol": s, "status": "pending", "signal": None} for s in tickers]
        self.write()

    # per-ticker lifecycle ---------------------------------------------------
    def restore_ticker(self, symbol: str, signal: str) -> None:
        """Ticker already analysed in an earlier (resumed) run: shows the signal without running the agents."""
        self._ticker(symbol).update(status="done", signal=signal, resumed=True)
        self.event("decision", f"{symbol}: {signal} (from the interrupted run, not repeated)", symbol=symbol)

    def start_ticker(self, symbol: str) -> None:
        self.data["current"] = symbol
        self._seen.clear()
        self._last_debate.clear()
        t = self._ticker(symbol)
        t.update(status="running", started=_now())
        self.data["stages"] = {
            s: ("running" if s in self.analysts else "skip") if s in REPORT_KEY.values() else "pending"
            for s in STAGES
        }
        self.event("system", f"{symbol}: analysts at work")

    def finish_ticker(self, symbol: str, signal: str) -> None:
        t = self._ticker(symbol)
        t.update(status="error" if signal == "ERROR" else "done", signal=signal, finished=_now())
        if signal != "ERROR":
            self.data["stages"] = {s: ("skip" if v == "skip" else "done") for s, v in self.data["stages"].items()}
        self.event("decision" if signal != "ERROR" else "error", f"{symbol}: final decision {signal}")
        self.data["current"] = None  # what comes next (plan, orders) no longer belongs to this ticker

    def finish(self, status: str = "done", error: str | None = None) -> None:
        self.data.update(status=status, phase=status, current=None, error=error)
        if error:
            self.event("error", error, write=False)
        self.write()

    # graph steps -----------------------------------------------------------
    def _stage(self, name: str, value: str) -> bool:
        stages = self.data["stages"]
        if stages.get(name) in (None, "skip", value) or stages.get(name) == "done":
            return False
        stages[name] = value
        return True

    def on_step(self, messages, state) -> None:
        for msg in messages:
            key = getattr(msg, "id", None) or (type(msg).__name__, str(getattr(msg, "content", ""))[:80])
            if key in self._seen:
                continue
            self._seen.add(key)
            for call in getattr(msg, "tool_calls", None) or []:
                name = call["name"] if isinstance(call, dict) else call.name
                args = call["args"] if isinstance(call, dict) else call.args
                shown = ", ".join(f"{k}={v}" for k, v in (args or {}).items())
                self.event("tool", f"{name}({shown})", write=False)
            content = getattr(msg, "content", "")
            if isinstance(content, list):
                content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
            if type(msg).__name__ == "AIMessage" and content and content.strip():
                self.event("message", content, write=False)

        if state:
            for key, stage in REPORT_KEY.items():
                if state.get(key) and self._stage(stage, "done"):
                    self.event("stage", f"{stage} report done", write=False)
            analysts_done = all(self.data["stages"][s] in ("done", "skip") for s in REPORT_KEY.values())

            debate = state.get("investment_debate_state") or {}
            if analysts_done and (debate.get("bull_history") or debate.get("bear_history")):
                self._stage("research", "running")
            self._debate_line("research", debate.get("current_response"))
            if state.get("investment_plan") and self._stage("research", "done"):
                self.event("stage", "Research Manager decided the investment plan", write=False)
                self._stage("trader", "running")
            if state.get("trader_investment_plan") and self._stage("trader", "done"):
                self.event("stage", "Trader made the proposal", write=False)
                self._stage("risk", "running")

            risk = state.get("risk_debate_state") or {}
            speaker = (risk.get("latest_speaker") or "").lower()
            if speaker:
                self._debate_line("risk", risk.get(f"current_{speaker}_response"))
            if state.get("final_trade_decision") and self._stage("risk", "done"):
                self.event("stage", "Portfolio Manager made the final decision", write=False)
        self.write()

    def _debate_line(self, where: str, text: str | None) -> None:
        if text and text != self._last_debate.get(where):
            self._last_debate[where] = text
            self.event("debate", text, write=False)


def live_graph_class():
    """TradingAgentsGraph subclass that reports every step of the graph."""
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    class LiveGraph(TradingAgentsGraph):
        on_step = None

        def stream_run(self, graph_input, **args):
            for messages, state in super().stream_run(graph_input, **args):
                if self.on_step is not None:
                    try:
                        self.on_step(messages, state)
                    except Exception:  # the dashboard must never stop the analysis
                        pass
                yield messages, state

    return LiveGraph
