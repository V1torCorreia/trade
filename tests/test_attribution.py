import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from bridge import attribution, dashboard, probe_models


class Answer(BaseModel):
    text: str


@pytest.fixture
def server(monkeypatch):
    """Local stand-in for OpenRouter; yields (base URL, headers of each request)."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers)
            call = {"id": "1", "type": "function", "function": {"name": "Answer", "arguments": '{"text": "ok"}'}}
            body = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [
                {"index": 0, "finish_reason": "tool_calls",
                 "message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(attribution, "OPENROUTER_HOST", "127.0.0.1")
    monkeypatch.delenv("OPENROUTER_APP_URL", raising=False)
    yield f"http://127.0.0.1:{httpd.server_port}/v1", seen
    httpd.shutdown()
    httpd.server_close()


def assert_identified(sent):
    assert {name: sent[name] for name in attribution.HEADERS} == attribution.HEADERS


def test_every_kind_of_call_sends_the_headers(server):
    url, seen = server
    llm = ChatOpenAI(model="m", base_url=url, api_key="x")
    assert attribution.attach(llm)
    llm.invoke("hi")
    llm.bind_tools([Answer]).invoke("hi")
    llm.with_structured_output(Answer, method="function_calling").invoke("hi")
    assert len(seen) == 3
    for sent in seen:
        assert_identified(sent)


def test_probe_sends_the_headers(server):
    url, seen = server
    assert probe_models.probe(url, "m", "x")[0]
    assert_identified(seen[0])


def test_other_providers_get_nothing():
    llm = ChatOpenAI(model="m", base_url="https://coarena.ai/api/v1", api_key="x")
    assert not attribution.attach(llm)
    assert not llm.model_kwargs
    assert attribution.headers(None) == {}


def test_app_url_comes_from_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_APP_URL", " https://trade.example.com ")
    sent = attribution.headers("https://openrouter.ai/api/v1")
    assert sent == {**attribution.HEADERS, "HTTP-Referer": "https://trade.example.com"}
    assert attribution.headers("https://coarena.ai/api/v1") == {}


def test_dashboard_serves_the_icon():
    httpd = HTTPServer(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/favicon.ico", timeout=5) as resp:
            assert resp.headers["Content-Type"] == "image/x-icon"
            assert resp.read() == dashboard.ICON.read_bytes()
    finally:
        httpd.shutdown()
        httpd.server_close()
