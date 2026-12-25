"""SQLite: подключение со схемой, транзакции, служебные функции."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

from brands import migrations


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        migrations.check(con)
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA journal_mode = WAL")
        schema = resources.files("brands").joinpath("schema.sql").read_text(encoding="utf-8")
        con.executescript(schema)
        if migrations.version(con) < migrations.VERSION:
            with tx(con):
                migrations.apply(con, schema)
        return con
    except BaseException:
        con.close()
        raise


def read_only(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def tx(con: sqlite3.Connection, *, immediate: bool = True):
    """Транзакция; вложенный вызов работает внутри уже открытой."""
    if con.in_transaction:
        yield
        return
    con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise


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
