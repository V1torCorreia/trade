"""A run's progress in runs/<date>/progress.json, so it can be resumed if the process dies.

It records what the run decided to analyse (the universe, scout included) and each ticker's signal
as soon as it finishes. `python -m bridge.run --resume` picks up the latest unfinished run and only
runs the agents on the missing tickers (the ones that ended in ERROR are repeated too).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from bridge.live import process_identity, run_is_dead

FILE = "progress.json"


class Progress:
    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data

    # create / load --------------------------------------------------------------
    @classmethod
    def new(cls, run_dir: Path, date: str, mode: str, analysts: list[str], universe: dict,
            tickers: list[str]) -> Progress:
        data = {"date": date, "mode": mode, "analysts": list(analysts), "universe": universe,
                "tickers": list(tickers), "signals": {}, "started": _now(), "finished": None, "resumes": 0}
        return cls(run_dir / FILE, data)

    @classmethod
    def load(cls, run_dir: Path) -> Progress | None:
        path = run_dir / FILE
        try:
            return cls(path, json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    # state ----------------------------------------------------------------------
    @property
    def date(self) -> str:
        return self.data["date"]

    @property
    def tickers(self) -> list[str]:
        return self.data["tickers"]

    @property
    def signals(self) -> dict[str, str]:
        return self.data["signals"]

    @property
    def finished(self) -> bool:
        return bool(self.data.get("finished"))

    def pending(self) -> list[str]:
        return [t for t in self.tickers if t not in self.signals]

    def is_alive(self) -> bool:
        """Is the process that wrote this still running? When unsure (another machine) it says no."""
        return run_is_dead(self.data) is False

    # writing --------------------------------------------------------------------
    def claim(self, resumed: bool = False) -> None:
        """Marks this process as the owner of the run."""
        self.data.update(process_identity())
        if resumed:
            self.data["resumes"] = self.data.get("resumes", 0) + 1
            self.data["resumed_at"] = _now()
        self.save()

    def record(self, symbol: str, signal: str) -> None:
        """Stores a ticker's signal; ERROR is not stored, so it is repeated on resume."""
        if signal != "ERROR":
            self.signals[symbol] = signal
            self.save()

    def mark_finished(self) -> None:
        self.data["finished"] = _now()
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


def find_resumable(runs: Path, max_age_hours: float, now: datetime | None = None) -> Progress | None:
    """The most recent run, if it was left unfinished and started less than max_age_hours ago."""
    if not runs.is_dir():
        return None
    days = sorted((p for p in runs.iterdir() if p.is_dir() and (p / FILE).is_file()), reverse=True)
    if not days:
        return None
    prog = Progress.load(days[0])
    if prog is None or prog.finished:
        return None
    started = datetime.fromisoformat(prog.data["started"])
    if (now or datetime.now()) - started > timedelta(hours=max_age_hours):
        return None
    return prog


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")
