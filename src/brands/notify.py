"""Алерты в Telegram (бот владельца). Без токена — сообщение уходит в stderr, шаг не падает.

Если настроена комната Matrix, сообщение дублируется туда.
Для жалоб и итогов перепроверки нужны квитанции обоих настроенных каналов."""
from __future__ import annotations

import http.client
import json
import os
import sys
import time
import urllib.parse
import urllib.request


def send(text: str, *, echo: bool = True) -> bool:
    """Полный текст — владельцу в Telegram и личную комнату Matrix.
    echo=False скрывает слова посетителя только в stderr (журнал systemd): при сбое там остаётся длина."""
    send_matrix(text)
    return send_telegram(text, echo=echo)


def send_telegram(text: str, *, echo: bool = True) -> bool:
    token, chat = os.environ.get("TG_BOT_TOKEN", ""), os.environ.get("TG_CHAT_ID", "")
    shown = text if echo else f"{len(text)} знаков, текст не выводится"
    if not token or not chat:
        print(f"[notify] не отправлено (нет TG_BOT_TOKEN или TG_CHAT_ID): {shown}", file=sys.stderr)
        return False
    body = json.dumps({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}).encode("utf-8")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("Telegram не подтвердил доставку")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # в журнал — тип и код ответа, без текста ошибки: InvalidURL (токен с пробелом) приводит адрес с токеном
        code = getattr(exc, "code", None)
        print(f"[notify] не отправлено ({type(exc).__name__}{f' {code}' if code else ''}): {shown}", file=sys.stderr)
        return False
    return True


def matrix_enabled() -> bool:
    return bool(os.environ.get("MATRIX_ACCESS_TOKEN") and os.environ.get("MATRIX_ROOM_ID"))


def send_matrix(text: str, *, delivery_id: str | None = None) -> bool:
    """Дубль в Matrix: MATRIX_ACCESS_TOKEN и MATRIX_ROOM_ID в brands.env, нет их — дубля нет.
    Сбой — строка в stderr без текста сообщения (в нём бывают слова посетителей)."""
    token, room = os.environ.get("MATRIX_ACCESS_TOKEN", ""), os.environ.get("MATRIX_ROOM_ID", "")
    if not token or not room:
        return False
    homeserver = os.environ.get("MATRIX_HOMESERVER", "").rstrip("/")
    if not homeserver:
        print("[notify] не задан MATRIX_HOMESERVER", file=sys.stderr)
        return False
    transaction = delivery_id or f"{time.time_ns()}-{os.getpid()}"
    request = urllib.request.Request(
        f"{homeserver}/_matrix/client/v3/rooms/{urllib.parse.quote(room, safe='')}"
        f"/send/m.room.message/brands-{transaction}",
        data=json.dumps({"msgtype": "m.text", "body": text}).encode("utf-8"), method="PUT",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if not isinstance(result, dict) or not isinstance(result.get("event_id"), str) or not result["event_id"].strip():
            raise ValueError("Matrix не подтвердил доставку")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        code = getattr(exc, "code", None)
        print(f"[notify] дубль в Matrix не отправлен ({type(exc).__name__}{f' {code}' if code else ''})",
              file=sys.stderr)
        return False
    return True
