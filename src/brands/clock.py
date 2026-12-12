"""Единственный источник времени: в тестах подменяется через set_now()."""
from __future__ import annotations

import datetime as dt
from time import monotonic

_override: dt.datetime | None = None


def now() -> dt.datetime:
    return _override if _override is not None else dt.datetime.now(dt.timezone.utc)


def now_iso() -> str:
    return now().replace(microsecond=0).isoformat()


def days_ago_iso(days: float) -> str:
    return (now() - dt.timedelta(days=days)).replace(microsecond=0).isoformat()


def today() -> dt.date:
    return now().date()


def set_now(value: dt.datetime | None) -> None:
    global _override
    _override = value
