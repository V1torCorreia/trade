from datetime import UTC, datetime

import pytest

from bridge.benchmark import adjusted_spy, daily_exposure, trading_day


# datas ------------------------------------------------------------------------------

def test_alpaca_close_stamp_belongs_to_the_previous_new_york_day():
    # o equity do fecho de segunda 16/11 vem marcado 17/11 01:00 UTC (20:00 em Nova Iorque)
    assert trading_day(datetime(2026, 11, 17, 1, 0, tzinfo=UTC)) == "2026-11-16"
    assert trading_day(datetime(2026, 7, 15, 1, 0, tzinfo=UTC)) == "2026-07-14"  # horário de verão
    assert trading_day(datetime(2026, 11, 17, 14, 30, tzinfo=UTC)) == "2026-11-17"  # execução na abertura


# exposição --------------------------------------------------------------------------------

HISTORY = [{"t": "2026-11-16", "equity": 1000.0}, {"t": "2026-11-17", "equity": 1000.0},
           {"t": "2026-11-18", "equity": 1010.0}]


def test_exposure_rebuilds_cash_backwards_from_today():
    fills = [{"t": "2026-11-17", "side": "buy", "qty": 2, "price": 100.0},   # -200 de caixa
             {"t": "2026-11-18", "side": "sell", "qty": 1, "price": 110.0}]  # +110
    # caixa hoje: 1000 - 200 + 110 = 910
    assert daily_exposure(HISTORY, fills, cash_now=910.0) == pytest.approx([0.0, 0.2, 100 / 1010])


def test_fills_after_the_history_count_as_later():
    # compra de hoje (depois do último fecho do histórico) não conta para esse fecho
    fills = [{"t": "2026-11-19", "side": "buy", "qty": 1, "price": 500.0}]
    assert daily_exposure(HISTORY, fills, cash_now=500.0)[-1] == pytest.approx(1 - 1000 / 1010)


def test_exposure_never_negative():
    assert daily_exposure([{"t": "2026-11-16", "equity": 1000.0}], [], cash_now=1003.0) == [0.0]


# SPY ajustado -------------------------------------------------------------------------------

def test_adjusted_spy_scales_each_day_by_its_exposure():
    spy = [{"t": "2026-11-16", "c": 100.0}, {"t": "2026-11-17", "c": 90.0}, {"t": "2026-11-18", "c": 99.0}]
    out = adjusted_spy(HISTORY, spy, [0.0, 0.5, 1.0])
    # dia 17: -10% com 50% investido = -5%; dia 18: +10% com 100% = 0.95 * 1.10
    assert [o["ret"] for o in out] == pytest.approx([0.0, -0.05, 0.95 * 1.10 - 1])
    assert [o["exposure"] for o in out] == [0.0, 0.5, 1.0]


def test_full_exposure_equals_spy_and_none_stays_flat():
    spy = [{"t": "2026-11-16", "c": 100.0}, {"t": "2026-11-17", "c": 90.0}, {"t": "2026-11-18", "c": 99.0}]
    assert adjusted_spy(HISTORY, spy, [1.0] * 3)[-1]["ret"] == pytest.approx(-0.01)
    assert [o["ret"] for o in adjusted_spy(HISTORY, spy, [0.0] * 3)] == [0.0, 0.0, 0.0]


def test_uses_last_spy_close_and_skips_days_before_the_first():
    history = [{"t": "2026-11-13", "equity": 1.0}, {"t": "2026-11-16", "equity": 1.0},
               {"t": "2026-11-17", "equity": 1.0}]
    spy = [{"t": "2026-11-16", "c": 100.0}]  # sem fecho a 13/11; 17/11 usa o de 16/11
    out = adjusted_spy(history, spy, [1.0] * 3)
    assert [o["t"] for o in out] == ["2026-11-16", "2026-11-17"]
    assert out[-1]["ret"] == 0.0
