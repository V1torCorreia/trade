"""Testa se os modelos do .env respondem e chamam ferramentas, antes de gastar uma corrida.

    python -m bridge.probe_models                 # os modelos quick/deep do .env
    python -m bridge.probe_models --free          # todos os modelos :free com tool calling
    python -m bridge.probe_models modelo1 modelo2 # modelos à escolha

Usa o fornecedor do .env (TRADINGAGENTS_LLM_PROVIDER + TRADINGAGENTS_LLM_BACKEND_URL); --free é só OpenRouter.
Cada modelo testado gasta uma chamada (conta para o limite do fornecedor).
Os modelos :free do OpenRouter mudam e ficam muitas vezes "rate-limited upstream": corre isto antes de uma corrida.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
OPENROUTER = "https://openrouter.ai/api/v1"
TOOL = {"type": "function", "function": {
    "name": "get_price", "description": "Get the latest price for a stock ticker",
    "parameters": {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]}}}


def free_tool_models() -> list[str]:
    with urllib.request.urlopen(f"{OPENROUTER}/models", timeout=30) as resp:
        data = json.load(resp)["data"]
    free = [m for m in data if m["id"].endswith(":free") and "tools" in (m.get("supported_parameters") or [])]
    free.sort(key=lambda m: -m.get("created", 0))  # mais recentes primeiro
    return [m["id"] for m in free]


def endpoint() -> tuple[str, str]:
    """(base URL, chave) do fornecedor no .env, com a mesma resolução que o TradingAgents."""
    from tradingagents.llm_clients.api_key_env import get_api_key_env
    from tradingagents.llm_clients.openai_client import OPENAI_COMPATIBLE_PROVIDERS

    provider = os.environ.get("TRADINGAGENTS_LLM_PROVIDER", "openrouter").lower()
    spec = OPENAI_COMPATIBLE_PROVIDERS.get(provider)
    if spec is None:
        raise SystemExit(f"Fornecedor {provider!r} não é OpenAI-compatible; o probe só fala Chat Completions.")
    api = (os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL") or spec.base_url or "https://api.openai.com/v1").rstrip("/")
    key_env = get_api_key_env(provider)
    key = os.environ.get(key_env) if key_env else None
    if not key:
        raise SystemExit(f"Falta {key_env} no .env.")
    return api, key


def probe(api: str, model: str, key: str) -> tuple[bool, str]:
    body = json.dumps({"model": model, "max_tokens": 300, "tools": [TOOL],
                       "messages": [{"role": "user", "content": "What is NVDA trading at? Use the tool."}]}).encode()
    req = urllib.request.Request(f"{api}/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            msg = json.load(resp)["choices"][0]["message"]
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read())["error"]
            detail = (err.get("metadata") or {}).get("raw") or err.get("message")
        except (ValueError, KeyError, TypeError):
            detail = exc.reason
        return False, f"HTTP {exc.code}: {str(detail)[:110]}"
    except Exception as exc:  # timeouts, rede
        return False, f"{type(exc).__name__}: {exc}"
    calls = msg.get("tool_calls")
    if not calls:
        return False, f"respondeu sem chamar a ferramenta: {str(msg.get('content'))[:80]!r}"
    fn = calls[0]["function"]
    return True, f"{fn['name']}({fn['arguments']})"


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("models", nargs="*", help="IDs de modelos; por omissão os do .env")
    p.add_argument("--free", action="store_true", help="testa todos os modelos :free com tool calling")
    args = p.parse_args(argv)

    load_dotenv(ROOT / ".env")
    api, key = endpoint()

    if args.models:
        models = args.models
    elif args.free:
        if "openrouter.ai" not in api:
            raise SystemExit("--free só funciona com o OpenRouter.")
        models = free_tool_models()
    else:
        models = list(dict.fromkeys(m for m in (os.environ.get("TRADINGAGENTS_QUICK_THINK_LLM"),
                                                 os.environ.get("TRADINGAGENTS_DEEP_THINK_LLM")) if m))
    print(f"Endpoint: {api}")

    width = max(map(len, models), default=0)
    ok_count = 0
    for model in models:
        t0 = time.time()
        ok, detail = probe(api, model, key)
        ok_count += ok
        print(f"{'OK  ' if ok else 'FAIL'} {model:<{width}}  {time.time() - t0:5.1f}s  {detail}", flush=True)
    print(f"\n{ok_count}/{len(models)} a responder com tool calling.")


if __name__ == "__main__":
    main()
