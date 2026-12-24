"""Push notifications through ntfy (NTFY_TOPIC in .env; without it nothing is sent).

    python -m bridge.ntfy "test message"     # checks that the phone receives it

NTFY_SERVER changes the server (default https://ntfy.sh) and NTFY_TOKEN authenticates on a protected topic.
A failed send only goes to stderr: an alert never stops the run.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request
from collections.abc import Iterable

DEFAULT_SERVER = "https://ntfy.sh"

_sent: set[str] = set()
_lock = threading.Lock()


def enabled() -> bool:
    return bool(os.environ.get("NTFY_TOPIC", "").strip())


def send(title: str, message: str, priority: int = 3, tags: Iterable[str] = (), click: str | None = None) -> bool:
    """Publishes a notification; returns whether it was accepted. Priority 1 (min) to 5 (urgent); `click` opens a URL."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    server = (os.environ.get("NTFY_SERVER") or DEFAULT_SERVER).strip().rstrip("/")
    # Publishing JSON to the server root avoids HTTP headers, which don't accept non-ASCII characters.
    payload = {"topic": topic, "title": title, "message": message, "priority": priority, "tags": list(tags)}
    if click:
        payload["click"] = click
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token := os.environ.get("NTFY_TOKEN", "").strip():
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(server, data=body, headers=headers), timeout=10):
            return True
    except Exception as exc:  # network, server, token
        print(f"ntfy: alert not sent ({type(exc).__name__}: {exc}): {title}", file=sys.stderr, flush=True)
        return False


def once(key: str, title: str, message: str, priority: int = 3, tags: Iterable[str] = (),
         click: str | None = None) -> bool:
    """Like send, but each `key` goes out only once per process (one run)."""
    with _lock:
        if key in _sent:
            return False
        _sent.add(key)
    return send(title, message, priority, tags, click)


if __name__ == "__main__":
    from pathlib import Path

    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    if not enabled():
        raise SystemExit("NTFY_TOPIC is missing from .env.")
    text = " ".join(sys.argv[1:]) or "Test: notifications are arriving."
    raise SystemExit(0 if send("Test", text, tags=["white_check_mark"]) else 1)
