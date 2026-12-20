"""Progresso de uma corrida em runs/<data>/progress.json, para a poder retomar se o processo morrer.

Fica gravado o que a corrida decidiu analisar (universo, já com o scout) e o sinal de cada ticker
assim que termina. `python -m bridge.run --resume` pega na última corrida por acabar e só corre
os agentes nos tickers que faltam (os que deram ERROR também se repetem).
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

    # criar / ler ----------------------------------------------------------------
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

    # estado ---------------------------------------------------------------------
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
        """O processo que escreveu isto ainda está a correr? Na dúvida (outra máquina) diz que não."""
        return run_is_dead(self.data) is False

    # escrita --------------------------------------------------------------------
    def claim(self, resumed: bool = False) -> None:
        """Marca este processo como o dono da corrida."""
        self.data.update(process_identity())
        if resumed:
            self.data["resumes"] = self.data.get("resumes", 0) + 1
            self.data["resumed_at"] = _now()
        self.save()

    def record(self, symbol: str, signal: str) -> None:
        """Guarda o sinal de um ticker; ERROR não se guarda, para ser repetido ao retomar."""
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
    """A corrida mais recente, se ficou por acabar e começou há menos de max_age_hours."""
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
