"""Checks that the .env models answer and call tools, before spending a run.

    python -m bridge.probe_models                 # the quick/deep models from .env
    python -m bridge.probe_models --free          # every :free model with tool calling
    python -m bridge.probe_models model1 model2   # models of your choice

Uses the provider from .env (TRADINGAGENTS_LLM_PROVIDER + TRADINGAGENTS_LLM_BACKEND_URL); --free is OpenRouter only.
Each model tested costs one call (it counts towards the provider's limit).
OpenRouter's :free models change and are often "rate-limited upstream": run this before a run.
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

from bridge import attribution
from bridge.model_health import fetch_catalogue, free_tool_models

ROOT = Path(__file__).resolve().parent.parent
TOOL = {"type": "function", "function": {
    "name": "get_price", "description": "Get the latest price for a stock ticker",
    "parameters": {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]}}}


def endpoint() -> tuple[str, str]:
    """(base URL, key) of the provider in .env, resolved the same way as TradingAgents."""
    from tradingagents.llm_clients.api_key_env import get_api_key_env
    from tradingagents.llm_clients.openai_client import OPENAI_COMPATIBLE_PROVIDERS

    provider = os.environ.get("TRADINGAGENTS_LLM_PROVIDER", "openrouter").lower()
    spec = OPENAI_COMPATIBLE_PROVIDERS.get(provider)
    if spec is None:
        raise SystemExit(f"Provider {provider!r} is not OpenAI-compatible; the probe only speaks Chat Completions.")
    api = (os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL") or spec.base_url or "https://api.openai.com/v1").rstrip("/")
    key_env = get_api_key_env(provider)
    key = os.environ.get(key_env) if key_env else None
    if not key:
        raise SystemExit(f"{key_env} is missing from .env.")
    return api, key


def probe(api: str, model: str, key: str) -> tuple[bool, str]:
    body = json.dumps({"model": model, "max_tokens": 300, "tools": [TOOL],
                       "messages": [{"role": "user", "content": "What is NVDA trading at? Use the tool."}]}).encode()
    req = urllib.request.Request(f"{api}/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          **attribution.headers(api)})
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
    except Exception as exc:  # timeouts, network
        return False, f"{type(exc).__name__}: {exc}"
    calls = msg.get("tool_calls")
    if not calls:
        return False, f"answered without calling the tool: {str(msg.get('content'))[:80]!r}"
    fn = calls[0]["function"]
    return True, f"{fn['name']}({fn['arguments']})"


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("models", nargs="*", help="model IDs; defaults to the ones in .env")
    p.add_argument("--free", action="store_true", help="tests every :free model with tool calling")
    args = p.parse_args(argv)

    load_dotenv(ROOT / ".env")
    api, key = endpoint()

    if args.models:
        models = args.models
    elif args.free:
        if "openrouter.ai" not in api:
            raise SystemExit("--free only works with OpenRouter.")
        models = free_tool_models(fetch_catalogue())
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
    print(f"\n{ok_count}/{len(models)} answering with tool calling.")


if __name__ == "__main__":
    main()
