"""Estado ao vivo de uma corrida, escrito em runs/live.json para o dashboard ler."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# Etapas por ticker, pela ordem em que o grafo do TradingAgents as percorre.
STAGES = ("market", "social", "news", "fundamentals", "research", "trader", "risk")
REPORT_KEY = {"market_report": "market", "sentiment_report": "social",
              "news_report": "news", "fundamentals_report": "fundamentals"}
FEED_SIZE = 80


def _boot_id() -> str | None:
    """Muda a cada arranque da máquina (Linux); serve para saber que houve reboot desde a corrida."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def _start_ticks(pid: int) -> int | None:
    """Instante de arranque do processo (Linux, em ticks desde o boot); distingue um PID reaproveitado."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[19])  # campo 22; o nome entre () pode ter espaços
    except (OSError, ValueError, IndexError):
        return None


def process_identity() -> dict:
    """O que é preciso para, mais tarde, saber se este processo ainda está vivo."""
    pid = os.getpid()
    return {"pid": pid, "host": socket.gethostname(), "boot_id": _boot_id(), "pid_start": _start_ticks(pid)}


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) no Windows MATA o processo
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
    """True se o processo que escreveu `info` (pid/host/boot_id) já não existe; None se não dá para saber."""
    pid = info.get("pid")
    if not pid or info.get("host") != socket.gethostname():
        return None
    boot = _boot_id()
    if info.get("boot_id") and boot and info["boot_id"] != boot:
        return True  # a máquina reiniciou desde então
    if not _pid_alive(int(pid)):
        return True
    started = info.get("pid_start")
    return started is not None and _start_ticks(int(pid)) != started  # outro programa com o mesmo PID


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

    # escrita ---------------------------------------------------------------
    def write(self) -> None:
        with self._lock:
            self.data["updated"] = _now()
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            for _ in range(20):  # no Windows o replace falha se o servidor estiver a ler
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
        """Substitui a lista (depois de juntar posições abertas e o scout), mantendo o estado dos que já lá estavam."""
        old = {t["symbol"]: t for t in self.data["tickers"]}
        self.data["tickers"] = [old.get(s) or {"symbol": s, "status": "pending", "signal": None} for s in tickers]
        self.write()

    # ciclo de vida por ticker -----------------------------------------------
    def restore_ticker(self, symbol: str, signal: str) -> None:
        """Ticker já analisado numa corrida anterior (retomada): mostra o sinal sem correr os agentes."""
        self._ticker(symbol).update(status="done", signal=signal, resumed=True)
        self.event("decision", f"{symbol}: {signal} (da corrida interrompida, não repetido)", symbol=symbol)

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
        self.event("system", f"{symbol}: analistas a trabalhar")

    def finish_ticker(self, symbol: str, signal: str) -> None:
        t = self._ticker(symbol)
        t.update(status="error" if signal == "ERROR" else "done", signal=signal, finished=_now())
        if signal != "ERROR":
            self.data["stages"] = {s: ("skip" if v == "skip" else "done") for s, v in self.data["stages"].items()}
        self.event("decision" if signal != "ERROR" else "error", f"{symbol}: decisão final {signal}")
        self.data["current"] = None  # o que vem a seguir (plano, ordens) já não é deste ticker

    def finish(self, status: str = "done", error: str | None = None) -> None:
        self.data.update(status=status, phase=status, current=None, error=error)
        if error:
            self.event("error", error, write=False)
        self.write()

    # passos do grafo -------------------------------------------------------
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
                    self.event("stage", f"relatório {stage} concluído", write=False)
            analysts_done = all(self.data["stages"][s] in ("done", "skip") for s in REPORT_KEY.values())

            debate = state.get("investment_debate_state") or {}
            if analysts_done and (debate.get("bull_history") or debate.get("bear_history")):
                self._stage("research", "running")
            self._debate_line("research", debate.get("current_response"))
            if state.get("investment_plan") and self._stage("research", "done"):
                self.event("stage", "Research Manager decidiu o plano de investimento", write=False)
                self._stage("trader", "running")
            if state.get("trader_investment_plan") and self._stage("trader", "done"):
                self.event("stage", "Trader fez a proposta", write=False)
                self._stage("risk", "running")

            risk = state.get("risk_debate_state") or {}
            speaker = (risk.get("latest_speaker") or "").lower()
            if speaker:
                self._debate_line("risk", risk.get(f"current_{speaker}_response"))
            if state.get("final_trade_decision") and self._stage("risk", "done"):
                self.event("stage", "Portfolio Manager tomou a decisão final", write=False)
        self.write()

    def _debate_line(self, where: str, text: str | None) -> None:
        if text and text != self._last_debate.get(where):
            self._last_debate[where] = text
            self.event("debate", text, write=False)


def live_graph_class():
    """Subclasse do TradingAgentsGraph que avisa cada passo do grafo."""
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    class LiveGraph(TradingAgentsGraph):
        on_step = None

        def stream_run(self, graph_input, **args):
            for messages, state in super().stream_run(graph_input, **args):
                if self.on_step is not None:
                    try:
                        self.on_step(messages, state)
                    except Exception:  # o dashboard nunca pode parar a análise
                        pass
                yield messages, state

    return LiveGraph
