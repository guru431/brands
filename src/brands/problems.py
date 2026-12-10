"""Проблемы конвейера и сайта — не в Telegram, а в находки проекта (решение владельца 2026-10-15).

Открытые проблемы лежат в `problems.json` рядом с базой: ключ → запись для FINDINGS.md. Файл раз в сутки забирает
`_boss/cron/brands-problems-pull.py` на example.invalid: запись с новым ключом заводится в FINDINGS.md, снятый ключ удаляет
свою запись. Репетиция на копии базы (`BRANDS_DB` во временном каталоге) пишет в свой файл, боевых находок не трогает.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from brands import clock
from brands.fsutil import write_atomic


def _path(settings) -> Path:
    return settings.db_path.parent / "problems.json"


def load(settings) -> dict[str, dict]:
    path = _path(settings)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


@contextmanager
def _edit(settings):
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path.with_suffix(".lock"), timeout=30)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        previous = load(settings)
        current = dict(previous)
        yield current
        if current != previous:
            _save(settings, current)


def report(settings, key: str, title: str, what: str, proposal: str, priority: str = "P2") -> None:
    """Открыть или обновить проблему key. title — заголовок записи в FINDINGS.md: без дат и номеров сборок, иначе
    каждая ночь заводит новую запись вместо прежней."""
    with _edit(settings) as current:
        since = current.get(key, {}).get("since", clock.today().isoformat())
        current[key] = {"title": title, "what": what, "proposal": proposal, "priority": priority, "since": since}


def clear(settings, *keys: str) -> None:
    """Повод отпал: запись в FINDINGS.md удалит следующий забор."""
    with _edit(settings) as current:
        for key in keys:
            current.pop(key, None)


def _save(settings, current: dict[str, dict]) -> None:
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(current, ensure_ascii=False, indent=1).encode("utf-8"))
