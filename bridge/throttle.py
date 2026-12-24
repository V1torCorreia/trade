"""Caps LLM calls per minute (TRADINGAGENTS_LLM_RPM in .env), for providers with a tight rate limit.

TradingAgents has no limiter of its own. This wraps the client factory so that every model
created (quick, deep, scout) shares the same LangChain InMemoryRateLimiter: the limit is per key,
not per model. Without the variable, nothing changes.
"""

from __future__ import annotations

import os

_installed = False


def install() -> float | None:
    """Turns the limiter on if TRADINGAGENTS_LLM_RPM is set; returns the RPM or None."""
    global _installed
    raw = os.environ.get("TRADINGAGENTS_LLM_RPM", "").strip()
    if not raw or _installed:
        return float(raw) if raw else None
    rpm = float(raw)
    if rpm <= 0:
        raise ValueError(f"TRADINGAGENTS_LLM_RPM must be > 0, got {raw!r}")

    from langchain_core.rate_limiters import InMemoryRateLimiter
    from tradingagents.llm_clients import factory

    # max_bucket_size=1: no bursts, one call every 60/rpm seconds.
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

    # create_tier_client (used by the graph and the scout) calls the factory module's create_llm_client.
    factory.create_llm_client = create_llm_client
    _installed = True
    return rpm
