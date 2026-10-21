"""SQLite: подключение со схемой, транзакции, служебные функции."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from importlib import resources
from pathlib import Path


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(resources.files("brands").joinpath("schema.sql").read_text(encoding="utf-8"))
    return con


@contextmanager
def tx(con: sqlite3.Connection):
    """Транзакция; вложенный вызов работает внутри уже открытой."""
    if con.in_transaction:
        yield
        return
    con.execute("BEGIN")
    try:
        yield
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def seed(con: sqlite3.Connection, settings) -> None:
    """Справочник категорий по конфигу. Совпадает — ничего не пишется: читающие команды не открывают запись и не
    ждут блокировку, пока на debian идёт ночной цикл."""
    have = {r[0]: (r[1], r[2]) for r in con.execute("SELECT id, name, parent_id FROM category")}
    if all(have.get(c.id) == (c.name, c.parent) for c in settings.categories.values()):
        return
    with tx(con):
        for c in settings.categories.values():
            con.execute(
                "INSERT INTO category(id, name, parent_id) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name, parent_id = excluded.parent_id",
                (c.id, c.name, c.parent),
            )


def dump_text(con: sqlite3.Connection) -> list[str]:
    """Все строки всех таблиц текстом — для проверки на утечки физлиц."""
    out: list[str] = []
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for table in tables:
        for row in con.execute(f'SELECT * FROM "{table}"'):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return out
