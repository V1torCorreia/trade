"""Turns TradingAgents ratings into orders, with deterministic risk rules.

No network and no LLM: just arithmetic, so it can be tested. Long-only.

Rating -> target position value (max_pos = max_position_pct * equity):
    Buy          -> max_pos
    Overweight   -> at least overweight_fraction * max_pos (never reduces), up to max_pos
    Hold         -> keeps it
    Underweight  -> keeps underweight_keep of the current position
    Sell         -> 0 (closes)
    REVIEW/ERROR -> no order
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

RATINGS = ("Buy", "Overweight", "Hold", "Underweight", "Sell")


@dataclass(frozen=True)
class Risk:
    max_position_pct: float = 0.10   # cap per ticker, fraction of equity
    max_invested_pct: float = 0.60   # max total exposure, fraction of equity
    cash_buffer_pct: float = 0.05    # cash that is never spent, fraction of equity
    min_trade_usd: float = 50.0      # ignores adjustments smaller than this
    overweight_fraction: float = 0.5
    underweight_keep: float = 0.5

    def __post_init__(self):
        for name in ("max_position_pct", "max_invested_pct", "cash_buffer_pct",
                     "overweight_fraction", "underweight_keep"):
            value = getattr(self, name)
            if not 0 <= value <= 1:
                raise ValueError(f"risk.{name} must be between 0 and 1, it is {value}")
        if self.min_trade_usd < 1:
            raise ValueError("risk.min_trade_usd must be >= 1 (Alpaca's minimum)")


@dataclass(frozen=True)
class Holding:
    qty: float
    price: float

    @property
    def value(self) -> float:
        return self.qty * self.price


@dataclass
class Order:
    symbol: str
    side: str                 # "buy" | "sell"
    notional: float           # approximate value in USD
    qty: float | None = None  # sells: quantity; buys: None (uses notional)
    close_all: bool = False   # sell the whole position
    reason: str = ""


@dataclass
class Plan:
    orders: list[Order] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    targets: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"orders": [asdict(o) for o in self.orders], "notes": self.notes, "targets": self.targets}


def _floor(x: float, places: int) -> float:
    f = 10 ** places
    return math.floor(x * f) / f


def target_value(rating: str, current: float, max_pos: float, risk: Risk) -> float | None:
    if rating == "Buy":
        return max_pos
    if rating == "Overweight":
        return min(max_pos, max(current, risk.overweight_fraction * max_pos))
    if rating == "Hold":
        return current
    if rating == "Underweight":
        return current * risk.underweight_keep
    if rating == "Sell":
        return 0.0
    return None


def plan_orders(equity: float, cash: float, holdings: dict[str, Holding],
                signals: dict[str, str], risk: Risk) -> Plan:
    plan = Plan()
    max_pos = risk.max_position_pct * equity
    invested = sum(h.value for h in holdings.values() if h.qty > 0)
    sells: list[Order] = []
    buys: list[Order] = []

    for sym, rating in signals.items():
        h = holdings.get(sym)
        if h is not None and h.qty < 0:
            plan.notes.append(f"{sym}: short position in the account; ignored (long only)")
            continue
        current = h.value if h else 0.0
        target = target_value(rating, current, max_pos, risk)
        if target is None:
            plan.notes.append(f"{sym}: signal {rating!r} is not tradable; no order")
            continue
        plan.targets[sym] = round(target, 2)
        delta = target - current

        if h is not None and current > 0 and (target == 0 or delta <= -risk.min_trade_usd):
            close_all = target == 0
            qty = h.qty if close_all else min(h.qty, _floor(-delta / h.price, 6))
            sells.append(Order(sym, "sell", round(qty * h.price, 2), qty=qty,
                               close_all=close_all, reason=rating))
        elif delta >= risk.min_trade_usd:
            buys.append(Order(sym, "buy", _floor(delta, 2), reason=rating))

    # Money from the sells doesn't go into the budget: it may not be available yet.
    # Exposure, on the other hand, counts the sells, because they reduce risk.
    sold = sum(o.notional for o in sells)
    cash_budget = cash - risk.cash_buffer_pct * equity
    exposure_budget = risk.max_invested_pct * equity - (invested - sold)
    budget = max(0.0, min(cash_budget, exposure_budget))
    wanted = sum(o.notional for o in buys)
    if wanted > budget:
        scale = budget / wanted
        plan.notes.append(
            f"buys scaled to {scale:.0%} (budget {budget:,.2f} USD, requested {wanted:,.2f} USD)")
        for o in buys:
            o.notional = _floor(o.notional * scale, 2)
        for o in buys:
            if o.notional < risk.min_trade_usd:
                plan.notes.append(f"{o.symbol}: buy below the minimum after scaling; removed")
        buys = [o for o in buys if o.notional >= risk.min_trade_usd]

    plan.orders = sells + buys  # sells first
    return plan
