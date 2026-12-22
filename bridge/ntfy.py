"""Notificações push pelo ntfy (NTFY_TOPIC no .env; sem ele não se envia nada).

    python -m bridge.ntfy "mensagem de teste"     # confirma que o telemóvel recebe

NTFY_SERVER muda o servidor (por omissão https://ntfy.sh) e NTFY_TOKEN autentica num tópico protegido.
Um envio falhado só fica no stderr: um aviso nunca trava a corrida.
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
    """Publica uma notificação; devolve se foi aceite. Prioridade 1 (mínima) a 5 (urgente); `click` abre um URL."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    server = (os.environ.get("NTFY_SERVER") or DEFAULT_SERVER).strip().rstrip("/")
    # Publicar em JSON na raiz do servidor evita os headers HTTP, que não aceitam acentos.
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
    except Exception as exc:  # rede, servidor, token
        print(f"ntfy: aviso não enviado ({type(exc).__name__}: {exc}): {title}", file=sys.stderr, flush=True)
        return False


def once(key: str, title: str, message: str, priority: int = 3, tags: Iterable[str] = (),
         click: str | None = None) -> bool:
    """Como send, mas cada `key` só sai uma vez por processo (uma corrida)."""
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
        raise SystemExit("Falta NTFY_TOPIC no .env.")
    text = " ".join(sys.argv[1:]) or "Teste: as notificações chegam."
    raise SystemExit(0 if send("Teste", text, tags=["white_check_mark"]) else 1)
