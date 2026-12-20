"""SQLite: подключение со схемой, транзакции, служебные функции."""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from importlib import resources
from pathlib import Path


def _shelf_crawl_sql(con: sqlite3.Connection) -> str:
    row = con.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'shelf_crawl'").fetchone()
    if not row:
        raise sqlite3.DatabaseError("в схеме нет таблицы shelf_crawl")
    return row[0]


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    schema = resources.files("brands").joinpath("schema.sql").read_text(encoding="utf-8")
    con.executescript(schema)
    if "card_error" not in _shelf_crawl_sql(con):
        with closing(sqlite3.connect(":memory:")) as fresh:
            fresh.executescript(schema)
            definition = _shelf_crawl_sql(fresh)
        with tx(con, immediate=True):
            if "card_error" not in _shelf_crawl_sql(con):
                con.execute("ALTER TABLE shelf_crawl RENAME TO shelf_crawl_old")
                con.execute(definition)
                con.execute("INSERT INTO shelf_crawl SELECT * FROM shelf_crawl_old")
                con.execute("DROP TABLE shelf_crawl_old")
                con.execute("CREATE INDEX shelf_crawl_category ON shelf_crawl(category_id, run_at)")
    # При переходе сохраняем ещё доступные результаты старой изменяемой очереди.
    if not con.execute("SELECT 1 FROM recheck_history LIMIT 1").fetchone():
        con.execute("INSERT INTO recheck_history(edge_key, done_at, result) SELECT edge_key, done_at, result "
                    "FROM recheck WHERE done_at IS NOT NULL AND result IS NOT NULL "
                    "AND NOT EXISTS (SELECT 1 FROM recheck_history)")
    return con


def read_only(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def tx(con: sqlite3.Connection, *, immediate: bool = False):
    """Транзакция; вложенный вызов работает внутри уже открытой."""
    if con.in_transaction:
        yield
        return
    con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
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
