"""Limita as chamadas LLM por minuto (TRADINGAGENTS_LLM_RPM no .env), para fornecedores com rate limit apertado.

O TradingAgents não tem limitador próprio. Aqui embrulha-se a fábrica de clientes para que cada modelo
criado (quick, deep, scout) partilhe o mesmo InMemoryRateLimiter do LangChain: o limite é por chave,
não por modelo. Sem a variável, nada muda.
"""

from __future__ import annotations

import os

_installed = False


def install() -> float | None:
    """Liga o limitador se TRADINGAGENTS_LLM_RPM estiver definido; devolve o RPM ou None."""
    global _installed
    raw = os.environ.get("TRADINGAGENTS_LLM_RPM", "").strip()
    if not raw or _installed:
        return float(raw) if raw else None
    rpm = float(raw)
    if rpm <= 0:
        raise ValueError(f"TRADINGAGENTS_LLM_RPM tem de ser > 0, veio {raw!r}")

    from langchain_core.rate_limiters import InMemoryRateLimiter
    from tradingagents.llm_clients import factory

    # max_bucket_size=1: sem rajadas, uma chamada a cada 60/rpm segundos.
    limiter = InMemoryRateLimiter(requests_per_second=rpm / 60, check_every_n_seconds=0.2, max_bucket_size=1)
    original = factory.create_llm_client

    def create_llm_client(*args, **kwargs):
        client = original(*args, **kwargs)
        get_llm = client.get_llm

        def limited_get_llm():
            llm = get_llm()
            llm.rate_limiter = limiter
            return llm

        client.get_llm = limited_get_llm
        return client

    # create_tier_client (usado pelo grafo e pelo scout) chama o create_llm_client do módulo factory.
    factory.create_llm_client = create_llm_client
    _installed = True
    return rpm
