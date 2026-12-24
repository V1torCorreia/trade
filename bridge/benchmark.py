"""A fair benchmark for the portfolio: SPY at the same exposure.

SPY is the S&P 500 ETF (the ~500 largest US companies), the usual benchmark for the US market.
But the portfolio often sits largely in cash, and comparing it with SPY at 100% mixes two things:
the choice of stocks and the decision of how much to invest. In a falling month, being 70% in cash already
"beats" SPY without picking a single good stock; in a rising month, it loses to it even with good picks.

Here SPY enters each day at the fraction of equity the portfolio had invested that day, and the rest stays
in cash (at 0%). If the portfolio is above this line, the edge comes from the stocks it picked.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def trading_day(moment: datetime) -> str:
    """The trading day (New York) of a timezone-aware instant.

    Alpaca stamps each day's closing equity at 01:00 UTC of the next day (20:00 in New York, the end of
    after-hours): the UTC date of that point is the next day, the New York date is the right one.
    """
    return moment.astimezone(NEW_YORK).date().isoformat()


def daily_exposure(history: list[dict], fills: list[dict], cash_now: float) -> list[float]:
    """Fraction of equity invested at the close of each day in the history ({t, equity}).

    Alpaca's history only has equity. Each day's cash is rebuilt from the current cash by undoing the
    fills ({t, side, qty, price}) made after that day. Dividends and fees are left out: the error is small.
    """
    flows = [(f["t"], (f["qty"] * f["price"]) * (1 if f["side"] == "sell" else -1)) for f in fills]
    exposure = []
    for h in history:
        cash = cash_now - sum(value for day, value in flows if day > h["t"])
        exposure.append(max(0.0, (h["equity"] - cash) / h["equity"]) if h["equity"] else 0.0)
    return exposure


def adjusted_spy(history: list[dict], spy: list[dict], exposure: list[float]) -> list[dict]:
    """[{t, exposure, ret}]: cumulative SPY return at the same exposure, on history days with a SPY close.

    Uses the last SPY close up to each day (the same rule as the chart). A day's closing exposure applies
    to that day's return: orders fill at the open, so that is the portfolio that was in the market during the day.
    """
    closes = sorted((b["t"], b["c"]) for b in spy)

    def close_at(day: str) -> float | None:
        last = None
        for t, c in closes:
            if t > day:
                break
            last = c
        return last

    out, value, previous = [], 1.0, None
    for h, x in zip(history, exposure, strict=True):
        close = close_at(h["t"])
        if close is None:
            continue
        if previous is not None:
            value *= 1 + x * (close / previous - 1)
        previous = close
        out.append({"t": h["t"], "exposure": round(x, 4), "ret": round(value - 1, 6) + 0.0})  # no -0.0
    return out
