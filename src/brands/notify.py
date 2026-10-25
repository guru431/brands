"""Алерты в Telegram (бот владельца). Без токена — сообщение уходит в stderr, шаг не падает."""
from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.request


def send(text: str, *, echo: bool = True) -> bool:
    """echo=False — при сбое в stderr (журнал systemd) только длина: в тексте слова посетителей сайта."""
    token, chat = os.environ.get("TG_BOT_TOKEN", ""), os.environ.get("TG_CHAT_ID", "")
    shown = text if echo else f"{len(text)} знаков, текст не выводится"
    if not token or not chat:
        print(f"[notify] не отправлено (нет TG_BOT_TOKEN или TG_CHAT_ID): {shown}", file=sys.stderr)
        return False
    body = json.dumps({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}).encode("utf-8")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=20).read()
    except (OSError, http.client.HTTPException) as exc:
        # в журнал — тип и код ответа, без текста ошибки: InvalidURL (токен с пробелом) приводит адрес с токеном
        code = getattr(exc, "code", None)
        print(f"[notify] не отправлено ({type(exc).__name__}{f' {code}' if code else ''}): {shown}", file=sys.stderr)
        return False
    return True
