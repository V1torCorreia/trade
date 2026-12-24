from datetime import date

import httpx
import openai
import pytest

from bridge import fallback, model_health, ntfy

ULTRA = "nvidia/nemotron-3-ultra-550b-a55b:free"
SUPER = "nvidia/nemotron-3.5-super-vl:free"
GLM = "z-ai/glm-5.3:free"
TODAY = date(2026, 12, 22)


def entry(id, created=0, tools=True, expires=None):
    return {"id": id, "created": created, "expiration_date": expires,
            "supported_parameters": ["tools"] if tools else []}


CATALOGUE = [
    entry(SUPER, created=5), entry(ULTRA, created=4), entry(GLM, created=3),
    entry("openrouter/free"), entry("prime-intellect/intellect-4:free", created=9),
    entry("google/gemma-4-31b-it:free", created=1, tools=False), entry("openai/gpt-6-sol", created=10),
]


@pytest.fixture
def alerts(monkeypatch):
    """Isolates the module state and captures the alerts instead of sending them."""
    sent = []
    monkeypatch.setattr(ntfy, "_sent", set())
    monkeypatch.setattr(ntfy, "send", lambda title, message, priority=3, tags=(), click=None: sent.append(
        {"title": title, "message": message, "priority": priority, "click": click}) or True)
    monkeypatch.setattr(fallback, "_retired", set())
    monkeypatch.setenv("TRADINGAGENTS_LLM_FALLBACKS", f"{GLM},openrouter/free")
    return sent


def setup_run(monkeypatch, catalogue, tiers=(SUPER, ULTRA)):
    monkeypatch.setattr(model_health, "fetch_catalogue", lambda: catalogue)
    monkeypatch.setattr(model_health, "run_models",
                        lambda config: (list(tiers), [m for m in fallback.configured() if m not in tiers]))


# catalogue ------------------------------------------------------------------------

def test_free_tool_models_newest_first():
    assert model_health.free_tool_models(CATALOGUE) == ["prime-intellect/intellect-4:free", SUPER, ULTRA, GLM]


def test_missing_and_soon_expiring_models_are_problems():
    catalogue = [entry(SUPER, expires="2027-01-02"), entry(GLM, expires="2027-03-01")]
    problems = model_health.find_problems([SUPER, ULTRA, GLM], catalogue, TODAY)
    assert [(p.model, p.gone) for p in problems] == [(SUPER, False), (ULTRA, True)]
    assert problems[0].text == f"{SUPER}: OpenRouter retires it on 2027-01-02"


# start-up check ----------------------------------------------------------------------

def test_all_present_sends_nothing(alerts, monkeypatch):
    setup_run(monkeypatch, CATALOGUE)
    assert model_health.check({}, TODAY) == []
    assert alerts == [] and fallback._retired == set()


def test_gone_tier_model_is_retired_and_alerted_with_suggestions(alerts, monkeypatch):
    setup_run(monkeypatch, [e for e in CATALOGUE if e["id"] != ULTRA])
    [problem] = model_health.check({}, TODAY)
    assert problem.gone and problem.text == f"{ULTRA}: no longer exists on OpenRouter; this run uses the reserve {GLM}"
    assert fallback._retired == {ULTRA}
    [alert] = alerts
    assert alert["priority"] == 4 and alert["click"] == model_health.FREE_MODELS_PAGE
    assert "- prime-intellect/intellect-4:free" in alert["message"]
    assert f"- {SUPER}" not in alert["message"]  # already in use: not a suggestion


def test_gone_reserve_leaves_the_reserves(alerts, monkeypatch):
    setup_run(monkeypatch, [e for e in CATALOGUE if e["id"] != GLM])
    [problem] = model_health.check({}, TODAY)
    assert problem.text.endswith("; dropped from the reserves for this run")
    assert fallback.resolve(ULTRA, fallback.configured()) == (ULTRA, ["openrouter/free"])


def test_expiring_model_only_warns(alerts, monkeypatch):
    catalogue = [entry(SUPER, expires="2027-01-01") if e["id"] == SUPER else e for e in CATALOGUE]
    setup_run(monkeypatch, catalogue)
    [problem] = model_health.check({}, TODAY)
    assert not problem.gone and fallback._retired == set()
    assert alerts[0]["priority"] == 3


def test_not_on_openrouter_skips_the_catalogue(alerts, monkeypatch):
    setup_run(monkeypatch, None, tiers=())
    monkeypatch.setattr(model_health, "fetch_catalogue", lambda: pytest.fail("should not read the catalogue"))
    assert model_health.check({}, TODAY) == []


# during the run -------------------------------------------------------------------------

def test_reserve_alert_once_per_model(alerts):
    model_health.reserve_answered(ULTRA, GLM)
    model_health.reserve_answered(ULTRA, "openrouter/free")
    model_health.reserve_answered(SUPER, GLM)
    assert len(alerts) == 2


def api_error(status=404):
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return openai.NotFoundError("Provider returned error", response=httpx.Response(status, request=request), body=None)


def test_llm_errors_are_recognised_through_the_cause_chain():
    try:
        try:
            raise api_error()
        except openai.APIError as inner:
            raise RuntimeError("graph failed") from inner
    except RuntimeError as outer:
        assert model_health.is_llm_error(outer)
    assert not model_health.is_llm_error(KeyError("close"))


def test_ticker_error_alerts_once_and_only_for_llm_errors(alerts):
    model_health.ticker_failed("NVDA", KeyError("close"))
    model_health.ticker_failed("AAPL", api_error())
    model_health.ticker_failed("MSFT", api_error())
    [alert] = alerts
    assert alert["priority"] == 4 and alert["message"].startswith("AAPL: NotFoundError")
