from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_openai import ChatOpenAI

from bridge import fallback

ULTRA = "nvidia/nemotron-3-ultra-550b-a55b:free"
RESERVES = ["z-ai/glm-5.3:free", "openrouter/free"]


def llm(model=ULTRA, base_url="https://openrouter.ai/api/v1"):
    return ChatOpenAI(model=model, base_url=base_url, api_key="x")


def result(model):
    return LLMResult(generations=[[ChatGeneration(message=AIMessage(""))]], llm_output={"model_name": model})


# configuração ---------------------------------------------------------------------

def test_list_comes_from_env_trimmed_and_deduped(monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_LLM_FALLBACKS", " z-ai/glm-5.3:free , openrouter/free,,openrouter/free")
    assert fallback.configured() == RESERVES


def test_no_env_means_no_fallbacks(monkeypatch):
    monkeypatch.delenv("TRADINGAGENTS_LLM_FALLBACKS", raising=False)
    assert fallback.configured() == []


# attach ---------------------------------------------------------------------------

def test_attach_sends_reserves_and_keeps_other_extra_body():
    m = llm()
    m.extra_body = {"reasoning": {"effort": "high"}}
    assert fallback.attach(m, RESERVES)
    assert m.extra_body == {"reasoning": {"effort": "high"}, "models": RESERVES}
    assert any(isinstance(cb, fallback.FallbackWatch) for cb in m.callbacks)


def test_attach_drops_the_tier_model_from_its_own_reserves():
    m = llm(model="z-ai/glm-5.3:free")
    fallback.attach(m, RESERVES)
    assert m.extra_body["models"] == ["openrouter/free"]


def test_attach_skips_when_nothing_is_left():
    m = llm(model="openrouter/free")
    assert not fallback.attach(m, ["openrouter/free"])
    assert m.extra_body is None


def test_attach_ignores_other_providers():
    m = llm(base_url="https://coarena.ai/api/v1")
    assert not fallback.attach(m, RESERVES)
    assert m.extra_body is None and not m.callbacks


# quem respondeu ---------------------------------------------------------------------

def test_dated_variant_of_the_same_model_is_not_a_fallback():
    assert fallback.same_model(ULTRA, ULTRA)
    assert fallback.same_model(ULTRA, "nvidia/nemotron-3-ultra-550b-a55b-20260604:free")
    assert not fallback.same_model(ULTRA, "z-ai/glm-5.3:free")
    assert not fallback.same_model("nvidia/nemotron-3", "nvidia/nemotron-3.5-super-vl:free")


def test_watch_notifies_only_on_changes(monkeypatch):
    notes = []
    monkeypatch.setattr(fallback, "notify", lambda model, served: notes.append((model, served)))
    watch = fallback.FallbackWatch(ULTRA)
    for served in [ULTRA, "z-ai/glm-5.3:free", "liquid/lfm-3-1.7b:free", "z-ai/glm-5.3:free", ULTRA, ULTRA]:
        watch.on_llm_end(result(served))
    assert notes == [(ULTRA, "z-ai/glm-5.3:free"), (ULTRA, None)]
    assert fallback.describe(*notes[0]) == f"{ULTRA} falhou; respondeu a reserva z-ai/glm-5.3:free"
    assert fallback.describe(*notes[1]) == f"{ULTRA} voltou a responder"


def test_watch_reads_model_from_message_when_llm_output_is_empty(monkeypatch):
    notes = []
    monkeypatch.setattr(fallback, "notify", lambda model, served: notes.append((model, served)))
    msg = AIMessage("", response_metadata={"model_name": "z-ai/glm-5.3:free"})
    fallback.FallbackWatch(ULTRA).on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]))
    assert notes == [(ULTRA, "z-ai/glm-5.3:free")]


# modelos retirados do OpenRouter ------------------------------------------------------

def test_retired_reserve_leaves_the_list(monkeypatch):
    # um ID inexistente em `models` faz o OpenRouter recusar o pedido inteiro (400)
    monkeypatch.setattr(fallback, "_retired", {"z-ai/glm-5.3:free"})
    m = llm()
    fallback.attach(m, RESERVES)
    assert m.model_name == ULTRA and m.extra_body["models"] == ["openrouter/free"]


def test_retired_tier_model_is_replaced_by_first_valid_reserve(monkeypatch):
    monkeypatch.setattr(fallback, "_retired", {ULTRA})
    m = llm()
    fallback.attach(m, RESERVES)
    assert m.model_name == "z-ai/glm-5.3:free" and m.extra_body["models"] == ["openrouter/free"]
    watch = next(cb for cb in m.callbacks if isinstance(cb, fallback.FallbackWatch))
    assert watch.model == "z-ai/glm-5.3:free"


def test_retired_model_without_valid_reserve_stays(monkeypatch):
    monkeypatch.setattr(fallback, "_retired", {ULTRA, "z-ai/glm-5.3:free", "openrouter/free"})
    assert fallback.resolve(ULTRA, RESERVES) == (ULTRA, [])
