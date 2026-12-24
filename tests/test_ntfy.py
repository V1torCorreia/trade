import json
import urllib.error

import pytest

from bridge import ntfy


@pytest.fixture
def posts(monkeypatch):
    """Captures what would be published, without network."""
    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(req, timeout):
        sent.append({"url": req.full_url, "headers": dict(req.header_items()), "body": json.loads(req.data)})
        return Response()

    monkeypatch.setattr(ntfy.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ntfy, "_sent", set())
    for var in ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    return sent


def test_without_topic_nothing_is_sent(posts):
    assert not ntfy.send("t", "m")
    assert posts == []


def test_publishes_json_to_server_root(posts, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "my-topic")
    assert ntfy.send("LLM model needs replacing", "no longer exists", priority=4, tags=["warning"])
    [post] = posts
    assert post["url"] == "https://ntfy.sh"
    assert post["body"] == {"topic": "my-topic", "title": "LLM model needs replacing", "message": "no longer exists",
                            "priority": 4, "tags": ["warning"]}
    assert "Authorization" not in post["headers"]


def test_click_opens_a_url(posts, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "t")
    ntfy.send("t", "m", click="https://openrouter.ai/models?q=free")
    assert posts[0]["body"]["click"] == "https://openrouter.ai/models?q=free"


def test_custom_server_and_token(posts, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("NTFY_SERVER", "https://ntfy.example.org/")
    monkeypatch.setenv("NTFY_TOKEN", "tk_abc")
    ntfy.send("t", "m")
    assert posts[0]["url"] == "https://ntfy.example.org"
    assert posts[0]["headers"]["Authorization"] == "Bearer tk_abc"


def test_once_sends_each_key_once(posts, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "t")
    assert ntfy.once("k", "t", "1")
    assert not ntfy.once("k", "t", "2")
    assert ntfy.once("other", "t", "3")
    assert [p["body"]["message"] for p in posts] == ["1", "3"]


def test_send_failure_never_raises(monkeypatch, capsys):
    monkeypatch.setenv("NTFY_TOPIC", "t")

    def down(req, timeout):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(ntfy.urllib.request, "urlopen", down)
    assert not ntfy.send("Title", "m")
    assert "alert not sent" in capsys.readouterr().err
