"""OpenRouter model health: alerts (ntfy) when a model in .env needs replacing.

- When the run starts, checks OpenRouter's catalogue (one free read, no rate limit spent) that each
  tier's model and the reserves exist. One that no longer exists leaves the run (see fallback.retire); one
  with a retirement date within the next EXPIRY_DAYS days only raises an alert. The alert lists the newest
  :free models that call tools, to pick the replacement from.
- During the run: the first time a reserve answers in place of each model, and the first stock that
  ends in ERROR because of an LLM error.

Each alert goes out at most once per run.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, timedelta

from bridge import fallback, ntfy

CATALOGUE_URL = "https://openrouter.ai/api/v1/models"
FREE_MODELS_PAGE = "https://openrouter.ai/models?q=free"
EXPIRY_DAYS = 14
SUGGESTIONS = 6


@dataclass(frozen=True)
class Problem:
    model: str
    text: str
    gone: bool  # no longer exists (calls fail) or only has a retirement date


def fetch_catalogue() -> list[dict]:
    with urllib.request.urlopen(CATALOGUE_URL, timeout=30) as resp:
        return json.load(resp)["data"]


def free_tool_models(catalogue: list[dict]) -> list[str]:
    """The :free models that call tools, newest first."""
    free = [m for m in catalogue if m["id"].endswith(":free") and "tools" in (m.get("supported_parameters") or [])]
    free.sort(key=lambda m: -m.get("created", 0))
    return [m["id"] for m in free]


def find_problems(models: list[str], catalogue: list[dict], today: date, days: int = EXPIRY_DAYS) -> list[Problem]:
    by_id = {m["id"]: m for m in catalogue}
    problems = []
    for model in models:
        entry = by_id.get(model)
        if entry is None:
            problems.append(Problem(model, f"{model}: no longer exists on OpenRouter", gone=True))
            continue
        expires = (entry.get("expiration_date") or "")[:10]
        if expires and date.fromisoformat(expires) <= today + timedelta(days=days):
            problems.append(Problem(model, f"{model}: OpenRouter retires it on {expires}", gone=False))
    return problems


def run_models(config: dict) -> tuple[list[str], list[str]]:
    """(tier models, reserves) the run will request from OpenRouter; empty if it doesn't use OpenRouter."""
    from tradingagents.llm_clients.factory import create_tier_client

    tiers = []
    for tier in ("quick", "deep"):
        llm = create_tier_client(config, tier).get_llm()  # makes no calls; only reads model and endpoint
        if fallback.OPENROUTER_HOST in (getattr(llm, "openai_api_base", None) or ""):
            tiers.append(llm.model_name)
    tiers = list(dict.fromkeys(tiers))
    return tiers, ([m for m in fallback.configured() if m not in tiers] if tiers else [])


def check(config: dict, today: date | None = None) -> list[Problem]:
    """Checks the models against the catalogue; drops the missing ones from the run and alerts via ntfy."""
    tiers, reserves = run_models(config)
    if not tiers:
        return []
    catalogue = fetch_catalogue()
    problems = find_problems([*tiers, *reserves], catalogue, today or date.today())
    if not problems:
        return []

    gone = [p.model for p in problems if p.gone]
    fallback.retire(gone)
    problems = [replace(p, text=p.text + consequence(p, tiers)) for p in problems]
    in_use = {*tiers, *reserves}
    suggestions = [m for m in free_tool_models(catalogue) if m not in in_use][:SUGGESTIONS]
    lines = [p.text for p in problems]
    lines += ["", "Replace it in .env. :free models with tools, newest first:", *(f"- {m}" for m in suggestions)]
    ntfy.once("catalogue", "LLM model needs replacing", "\n".join(lines), priority=4 if gone else 3,
              tags=["warning"], click=FREE_MODELS_PAGE)
    return problems


def consequence(problem: Problem, tiers: list[str]) -> str:
    """What the run does with a missing model (after fallback.retire)."""
    if not problem.gone:
        return ""
    if problem.model not in tiers:
        return "; dropped from the reserves for this run"
    replacement, _ = fallback.resolve(problem.model, fallback.configured())
    if replacement == problem.model:
        return "; no valid reserve, calls to this model will fail"
    return f"; this run uses the reserve {replacement}"


def reserve_answered(model: str, served: str) -> None:
    ntfy.once(f"reserve:{model}", "LLM model failed",
              f"{model} failed and the reserve {served} answered. The run goes on. If it happens again, "
              "replace it in .env (python -m bridge.probe_models --free).",
              priority=3, tags=["warning"], click=FREE_MODELS_PAGE)


def is_llm_error(exc: BaseException) -> bool:
    """An LLM API error (404, 429, 5xx...) somewhere in the cause chain, not a data or code error."""
    import openai

    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, openai.APIError):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def ticker_failed(ticker: str, exc: BaseException) -> None:
    if is_llm_error(exc):
        ntfy.once("llm-error", "Stock in ERROR: the LLM failed",
                  f"{ticker}: {type(exc).__name__}: {str(exc)[:300]}\n\nThe reserves (if any) failed too. "
                  "Other stocks that fail in this run won't alert again.", priority=4, tags=["rotating_light"])
