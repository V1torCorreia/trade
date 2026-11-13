import pytest

from bridge.sizing import Holding, Risk, plan_orders

RISK = Risk(max_position_pct=0.10, max_invested_pct=0.60, cash_buffer_pct=0.05, min_trade_usd=50)


def by_symbol(plan):
    return {o.symbol: o for o in plan.orders}


def test_buy_opens_full_position():
    plan = plan_orders(100_000, 100_000, {}, {"NVDA": "Buy"}, RISK)
    o = by_symbol(plan)["NVDA"]
    assert o.side == "buy" and o.notional == 10_000


def test_buy_trims_position_above_cap():
    plan = plan_orders(100_000, 50_000, {"NVDA": Holding(100, 150)}, {"NVDA": "Buy"}, RISK)
    o = by_symbol(plan)["NVDA"]
    assert o.side == "sell" and o.qty == pytest.approx(5000 / 150, abs=1e-6)


def test_overweight_never_reduces():
    plan = plan_orders(100_000, 50_000, {"AAPL": Holding(40, 200)}, {"AAPL": "Overweight"}, RISK)
    assert plan.orders == []  # 8000 já está acima de 50% de 10000


def test_overweight_tops_up_to_half_cap():
    plan = plan_orders(100_000, 50_000, {"AAPL": Holding(10, 200)}, {"AAPL": "Overweight"}, RISK)
    assert by_symbol(plan)["AAPL"].notional == 3000


def test_sell_closes_even_small_position():
    plan = plan_orders(100_000, 50_000, {"F": Holding(2, 10)}, {"F": "Sell"}, RISK)
    o = by_symbol(plan)["F"]
    assert o.close_all and o.qty == 2


def test_sell_without_position_does_nothing():
    assert plan_orders(100_000, 100_000, {}, {"F": "Sell"}, RISK).orders == []


def test_underweight_halves():
    plan = plan_orders(100_000, 50_000, {"MSFT": Holding(20, 400)}, {"MSFT": "Underweight"}, RISK)
    o = by_symbol(plan)["MSFT"]
    assert o.side == "sell" and o.qty == 10 and not o.close_all


def test_hold_and_review_do_nothing():
    holdings = {"MSFT": Holding(20, 400)}
    plan = plan_orders(100_000, 50_000, holdings, {"MSFT": "Hold", "NVDA": "REVIEW", "X": "ERROR"}, RISK)
    assert plan.orders == []
    assert any("REVIEW" in n for n in plan.notes)


def test_buys_scaled_to_cash_budget():
    # cash 15000, buffer 5000 -> orçamento 10000 para dois Buy de 10000
    plan = plan_orders(100_000, 15_000, {}, {"A": "Buy", "B": "Buy"}, RISK)
    assert sum(o.notional for o in plan.orders) == pytest.approx(10_000, abs=0.02)


def test_exposure_cap():
    # 55000 investidos, teto 60000 -> só 5000 de compras
    holdings = {f"H{i}": Holding(1, 5500) for i in range(10)}
    plan = plan_orders(100_000, 45_000, holdings, {"NEW": "Buy"}, RISK)
    assert by_symbol(plan)["NEW"].notional == pytest.approx(5000, abs=0.02)


def test_short_position_ignored():
    plan = plan_orders(100_000, 100_000, {"TSLA": Holding(-5, 300)}, {"TSLA": "Buy"}, RISK)
    assert plan.orders == []


def test_bad_risk_rejected():
    with pytest.raises(ValueError):
        Risk(max_position_pct=1.5)
