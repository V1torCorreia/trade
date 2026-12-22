"""Modelos de reserva no OpenRouter (TRADINGAGENTS_LLM_FALLBACKS no .env, IDs separados por vírgulas).

Os modelos :free caem sem aviso (404 "Provider returned error", 429, 5xx) e o cliente não repete um 404:
se a queda durar a corrida, todas as ações acabam em ERROR. Com a variável, cada pedido leva a lista no
parâmetro `models` do OpenRouter, que tenta primeiro o modelo do .env e, se este devolver um erro qualquer,
as reservas pela ordem dada, dentro do mesmo pedido. O modelo de cada tier sai da lista, por isso a mesma
lista serve ao quick e ao deep.

Um ID que já não exista no OpenRouter faz o pedido inteiro falhar com 400, mesmo que o modelo pedido esteja
bem. A corrida confirma os IDs no catálogo ao arrancar e passa os desaparecidos a `retire`: saem das reservas,
e um modelo de tier desaparecido dá lugar à primeira reserva válida.

Só vale para pedidos ao OpenRouter; sem a variável, nada muda. Quando uma reserva passa a responder no lugar
do modelo pedido, e quando este volta, `notify(modelo, quem_respondeu)` é chamado (None quando volta).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

OPENROUTER_HOST = "openrouter.ai"


def describe(model: str, served: str | None) -> str:
    return f"{model} falhou; respondeu a reserva {served}" if served else f"{model} voltou a responder"


# A corrida troca isto (dashboard + ntfy); fora dela vai para o stdout.
notify: Callable[[str, str | None], None] = lambda model, served: print(describe(model, served))

_installed = False
_retired: set[str] = set()


def configured() -> list[str]:
    raw = os.environ.get("TRADINGAGENTS_LLM_FALLBACKS", "")
    return list(dict.fromkeys(m.strip() for m in raw.split(",") if m.strip()))


def retire(models: Iterable[str]) -> None:
    """Marca IDs que já não existem no OpenRouter; vale para os clientes criados daqui em diante."""
    _retired.update(models)


def resolve(model: str, models: list[str]) -> tuple[str, list[str]]:
    """(modelo a pedir, reservas) sem os IDs retirados."""
    valid = [m for m in models if m not in _retired]
    if model in _retired and valid:
        model = valid[0]
    return model, [m for m in valid if m != model]


def same_model(requested: str, served: str) -> bool:
    """O OpenRouter pode responder com a versão datada do ID pedido (modelo-20260604:free)."""
    req, srv = requested.split(":")[0], served.split(":")[0]
    return srv == req or srv.startswith(req + "-")


def served_model(response: Any) -> str | None:
    name = (response.llm_output or {}).get("model_name")
    if not name and response.generations and response.generations[0]:
        message = getattr(response.generations[0][0], "message", None)
        name = getattr(message, "response_metadata", {}).get("model_name")
    return name


class FallbackWatch(BaseCallbackHandler):
    """Avisa quando quem respondeu deixa de ser (ou volta a ser) o modelo pedido; não a cada chamada."""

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
    """Põe as reservas num ChatOpenAI que fale com o OpenRouter; devolve se pôs."""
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
    """Liga as reservas se TRADINGAGENTS_LLM_FALLBACKS estiver definido; devolve a lista (vazia = desligado)."""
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

    # Como no throttle: create_tier_client (grafo e scout) chama o create_llm_client do módulo factory.
    factory.create_llm_client = create_llm_client
    _installed = True
    return models
