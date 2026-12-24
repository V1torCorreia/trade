"""Reserve models on OpenRouter (TRADINGAGENTS_LLM_FALLBACKS in .env, comma-separated IDs).

The :free models go down without warning (404 "Provider returned error", 429, 5xx) and the client doesn't retry a 404:
if the outage lasts the whole run, every stock ends in ERROR. With the variable set, each request carries the list in
OpenRouter's `models` parameter, which tries the .env model first and, if it returns any error,
the reserves in the given order, within the same request. Each tier's own model is dropped from the list, so the same
list serves both quick and deep.

An ID that no longer exists on OpenRouter makes the whole request fail with 400, even when the requested model is
fine. The run checks the IDs against the catalogue at start-up and passes the missing ones to `retire`: they leave the
reserves, and a missing tier model is replaced by the first valid reserve.

Only applies to requests to OpenRouter; without the variable, nothing changes. When a reserve starts answering in place
of the requested model, and when that model comes back, `notify(model, served_by)` is called (None when it comes back).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

OPENROUTER_HOST = "openrouter.ai"


def describe(model: str, served: str | None) -> str:
    return f"{model} failed; the reserve {served} answered" if served else f"{model} is answering again"


# The run replaces this (dashboard + ntfy); outside a run it goes to stdout.
notify: Callable[[str, str | None], None] = lambda model, served: print(describe(model, served))

_installed = False
_retired: set[str] = set()


def configured() -> list[str]:
    raw = os.environ.get("TRADINGAGENTS_LLM_FALLBACKS", "")
    return list(dict.fromkeys(m.strip() for m in raw.split(",") if m.strip()))


def retire(models: Iterable[str]) -> None:
    """Marks IDs that no longer exist on OpenRouter; applies to clients created from now on."""
    _retired.update(models)


def resolve(model: str, models: list[str]) -> tuple[str, list[str]]:
    """(model to request, reserves) without the retired IDs."""
    valid = [m for m in models if m not in _retired]
    if model in _retired and valid:
        model = valid[0]
    return model, [m for m in valid if m != model]


def same_model(requested: str, served: str) -> bool:
    """OpenRouter may answer with the dated version of the requested ID (model-20260604:free)."""
    req, srv = requested.split(":")[0], served.split(":")[0]
    return srv == req or srv.startswith(req + "-")


def served_model(response: Any) -> str | None:
    name = (response.llm_output or {}).get("model_name")
    if not name and response.generations and response.generations[0]:
        message = getattr(response.generations[0][0], "message", None)
        name = getattr(message, "response_metadata", {}).get("model_name")
    return name


class FallbackWatch(BaseCallbackHandler):
    """Notifies when the model that answered stops being (or becomes again) the requested one; not on every call."""

    def __init__(self, model: str):
        self.model = model
        self.on_reserve = False
        self._lock = threading.Lock()

    def on_llm_end(self, response, **kwargs) -> None:
        served = served_model(response)
        if not served:
            return
        reserve = not same_model(self.model, served)
        with self._lock:
            if reserve == self.on_reserve:
                return
            self.on_reserve = reserve
        notify(self.model, served if reserve else None)


def attach(llm: Any, models: list[str]) -> bool:
    """Adds the reserves to a ChatOpenAI that talks to OpenRouter; returns whether it did."""
    if OPENROUTER_HOST not in (getattr(llm, "openai_api_base", None) or ""):
        return False
    llm.model_name, reserve = resolve(llm.model_name, models)
    if not reserve:
        return False
    llm.extra_body = {**(llm.extra_body or {}), "models": reserve}
    watch = FallbackWatch(llm.model_name)
    if llm.callbacks is None or isinstance(llm.callbacks, list):
        llm.callbacks = [*(llm.callbacks or []), watch]
    else:
        llm.callbacks.add_handler(watch)
    return True


def install() -> list[str]:
    """Turns the reserves on if TRADINGAGENTS_LLM_FALLBACKS is set; returns the list (empty = off)."""
    global _installed
    models = configured()
    if not models or _installed:
        return models

    from tradingagents.llm_clients import factory

    original = factory.create_llm_client

    def create_llm_client(*args, **kwargs):
        client = original(*args, **kwargs)
        get_llm = client.get_llm

        def get_llm_with_fallbacks():
            llm = get_llm()
            attach(llm, models)
            return llm

        client.get_llm = get_llm_with_fallbacks
        return client

    # As in throttle: create_tier_client (graph and scout) calls the factory module's create_llm_client.
    factory.create_llm_client = create_llm_client
    _installed = True
    return models
