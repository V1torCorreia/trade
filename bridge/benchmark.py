"""Uma referência justa para a carteira: o SPY com a mesma exposição.

O SPY é o ETF do S&P 500 (as ~500 maiores empresas dos EUA), a referência habitual do mercado americano.
Mas a carteira fica muitas vezes com boa parte em caixa, e compará-la com o SPY a 100% mistura duas coisas:
a escolha das ações e a decisão de quanto investir. Num mês de queda, estar 70% em caixa já "bate" o SPY sem
escolher bem nenhuma ação; num mês de subida, perde para ele mesmo escolhendo bem.

Aqui o SPY entra, em cada dia, com a fração do equity que a carteira tinha investida nesse dia, e o resto fica
em caixa (a 0%). Se a carteira fica acima desta linha, a vantagem vem das ações escolhidas.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def trading_day(moment: datetime) -> str:
    """O dia de bolsa (Nova Iorque) de um instante com fuso.

    A Alpaca marca o equity de fecho de cada dia às 01:00 UTC do dia seguinte (20:00 em Nova Iorque, o fim do
    after-hours): a data UTC desse ponto é o dia seguinte, a de Nova Iorque é o dia certo.
    """
    return moment.astimezone(NEW_YORK).date().isoformat()


def daily_exposure(history: list[dict], fills: list[dict], cash_now: float) -> list[float]:
    """Fração do equity investida no fecho de cada dia do histórico ({t, equity}).

    O histórico da Alpaca só traz o equity. A caixa de cada dia reconstrói-se a partir da atual, desfazendo as
    execuções ({t, side, qty, price}) feitas depois desse dia. Dividendos e taxas não entram: o erro é pequeno.
    """
    flows = [(f["t"], (f["qty"] * f["price"]) * (1 if f["side"] == "sell" else -1)) for f in fills]
    exposure = []
    for h in history:
        cash = cash_now - sum(value for day, value in flows if day > h["t"])
        exposure.append(max(0.0, (h["equity"] - cash) / h["equity"]) if h["equity"] else 0.0)
    return exposure


def adjusted_spy(history: list[dict], spy: list[dict], exposure: list[float]) -> list[dict]:
    """[{t, exposure, ret}]: retorno acumulado do SPY à mesma exposição, nos dias do histórico com fecho do SPY.

    Usa o último fecho do SPY até cada dia (a mesma regra do gráfico). A exposição do fecho de um dia aplica-se
    ao retorno desse dia: as ordens executam na abertura, por isso é a carteira que esteve no mercado durante o dia.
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
        out.append({"t": h["t"], "exposure": round(x, 4), "ret": round(value - 1, 6) + 0.0})  # sem -0.0
    return out
