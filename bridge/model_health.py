"""Saúde dos modelos do OpenRouter: avisa (ntfy) quando é preciso trocar um modelo no .env.

- Ao arrancar a corrida, confirma no catálogo do OpenRouter (uma leitura grátis, sem gastar limite) que o
  modelo de cada tier e as reservas existem. Um que já não exista sai da corrida (ver fallback.retire); um
  com data de retirada nos próximos EXPIRY_DAYS dias só gera aviso. O aviso traz os :free mais recentes
  que chamam ferramentas, para escolher o substituto.
- Durante a corrida: a primeira vez que uma reserva responde no lugar de cada modelo, e a primeira ação que
  acaba em ERROR por um erro do LLM.

Cada aviso sai no máximo uma vez por corrida.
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
    gone: bool  # já não existe (as chamadas falham) ou só tem data de retirada


def fetch_catalogue() -> list[dict]:
    with urllib.request.urlopen(CATALOGUE_URL, timeout=30) as resp:
        return json.load(resp)["data"]


def free_tool_models(catalogue: list[dict]) -> list[str]:
    """Os :free que chamam ferramentas, mais recentes primeiro."""
    free = [m for m in catalogue if m["id"].endswith(":free") and "tools" in (m.get("supported_parameters") or [])]
    free.sort(key=lambda m: -m.get("created", 0))
    return [m["id"] for m in free]


def find_problems(models: list[str], catalogue: list[dict], today: date, days: int = EXPIRY_DAYS) -> list[Problem]:
    by_id = {m["id"]: m for m in catalogue}
    problems = []
    for model in models:
        entry = by_id.get(model)
        if entry is None:
            problems.append(Problem(model, f"{model}: já não existe no OpenRouter", gone=True))
            continue
        expires = (entry.get("expiration_date") or "")[:10]
        if expires and date.fromisoformat(expires) <= today + timedelta(days=days):
            problems.append(Problem(model, f"{model}: o OpenRouter retira-o a {expires}", gone=False))
    return problems


def run_models(config: dict) -> tuple[list[str], list[str]]:
    """(modelos de tier, reservas) que a corrida vai pedir ao OpenRouter; vazios se não usa o OpenRouter."""
    from tradingagents.llm_clients.factory import create_tier_client

    tiers = []
    for tier in ("quick", "deep"):
        llm = create_tier_client(config, tier).get_llm()  # não faz chamadas; só lê modelo e endpoint
        if fallback.OPENROUTER_HOST in (getattr(llm, "openai_api_base", None) or ""):
            tiers.append(llm.model_name)
    tiers = list(dict.fromkeys(tiers))
    return tiers, ([m for m in fallback.configured() if m not in tiers] if tiers else [])


def check(config: dict, today: date | None = None) -> list[Problem]:
    """Confirma os modelos no catálogo; retira da corrida os que já não existem e avisa por ntfy."""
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
    lines += ["", "Troca no .env. :free com ferramentas, mais recentes primeiro:", *(f"- {m}" for m in suggestions)]
    ntfy.once("catalogue", "Modelo LLM a substituir", "\n".join(lines), priority=4 if gone else 3,
              tags=["warning"], click=FREE_MODELS_PAGE)
    return problems


def consequence(problem: Problem, tiers: list[str]) -> str:
    """O que a corrida faz com um modelo desaparecido (depois de fallback.retire)."""
    if not problem.gone:
        return ""
    if problem.model not in tiers:
        return "; sai das reservas nesta corrida"
    replacement, _ = fallback.resolve(problem.model, fallback.configured())
    if replacement == problem.model:
        return "; sem reserva válida, as chamadas a este modelo vão falhar"
    return f"; esta corrida usa a reserva {replacement}"


def reserve_answered(model: str, served: str) -> None:
    ntfy.once(f"reserve:{model}", "Modelo LLM falhou",
              f"{model} falhou e respondeu a reserva {served}. A corrida continua. Se se repetir, "
              "troca-o no .env (python -m bridge.probe_models --free).",
              priority=3, tags=["warning"], click=FREE_MODELS_PAGE)


def is_llm_error(exc: BaseException) -> bool:
    """Erro da API do LLM (404, 429, 5xx...) algures na cadeia de causas, e não de dados ou do código."""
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
        ntfy.once("llm-error", "Ação em ERROR: o LLM falhou",
                  f"{ticker}: {type(exc).__name__}: {str(exc)[:300]}\n\nAs reservas (se houver) também falharam. "
                  "Outras ações que falhem nesta corrida não voltam a avisar.", priority=4, tags=["rotating_light"])
