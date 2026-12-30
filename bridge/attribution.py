"""Identifies the bot to OpenRouter, so its log shows a name in the App column instead of "Unknown".

OpenRouter identifies an app by the HTTP-Referer header (its unique URL); a localhost URL also needs the title.
The URL is a made-up .localhost name (reserved, never a real site), so nothing about the owner is sent; plain
localhost:4055 showed up in the log as the URL instead of the title. "hidden" asks OpenRouter to keep the app
out of its public rankings (it only counts on the app's first request).

OPENROUTER_APP_URL in .env replaces the URL. An icon needs a public one (the dashboard's domain): OpenRouter doesn't
document where icons come from, but the site's /favicon.ico is the likely source.

Only applies to requests to OpenRouter.
"""

from __future__ import annotations

import os
from typing import Any

from bridge.fallback import OPENROUTER_HOST

HEADERS = {
    "HTTP-Referer": "http://tradeagents.localhost:4055",
    "X-OpenRouter-Title": "TradeAgents",
    "X-OpenRouter-App-Visibility": "hidden",
}

_installed = False


def headers(base_url: str | None) -> dict[str, str]:
    if OPENROUTER_HOST not in (base_url or ""):
        return {}
    url = os.environ.get("OPENROUTER_APP_URL", "").strip()
    return {**HEADERS, "HTTP-Referer": url} if url else dict(HEADERS)


def attach(llm: Any) -> bool:
    """Adds the headers to a ChatOpenAI that talks to OpenRouter; returns whether it did."""
    extra = headers(getattr(llm, "openai_api_base", None))
    if not extra:
        return False
    # The HTTP client already exists, so default_headers would come too late; extra_headers goes with each request.
    kwargs = llm.model_kwargs or {}
    llm.model_kwargs = {**kwargs, "extra_headers": {**extra, **(kwargs.get("extra_headers") or {})}}
    return True


def install() -> None:
    """Every model created from now on (quick, deep, scout) identifies itself."""
    global _installed
    if _installed:
        return

    from tradingagents.llm_clients import factory

    original = factory.create_llm_client

    def create_llm_client(*args, **kwargs):
        client = original(*args, **kwargs)
        get_llm = client.get_llm

        def get_llm_with_attribution():
            llm = get_llm()
            attach(llm)
            return llm

        client.get_llm = get_llm_with_attribution
        return client

    # As in throttle: create_tier_client (graph and scout) calls the factory module's create_llm_client.
    factory.create_llm_client = create_llm_client
    _installed = True
