"""Последовательные обновления существующих баз после создания недостающих таблиц."""
import sqlite3
from contextlib import closing


def _shelf_crawl_sql(con: sqlite3.Connection) -> str:
    row = con.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'shelf_crawl'").fetchone()
    if not row:
        raise sqlite3.DatabaseError("в схеме нет таблицы shelf_crawl")
    return row[0]


def _history(con, schema):
    if "card_error" not in _shelf_crawl_sql(con):
        with closing(sqlite3.connect(":memory:")) as fresh:
            fresh.executescript(schema)
            definition = _shelf_crawl_sql(fresh)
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


def _page_checks(con, schema):
    if not any(r[1] == "empty" for r in con.execute("PRAGMA table_info(owner_page_version)")):
        con.execute("ALTER TABLE owner_page_version ADD COLUMN empty INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE owner_page_version AS v SET empty = 1 WHERE EXISTS ("
                    "SELECT 1 FROM owner_page_check p WHERE p.org_id = v.org_id AND p.url = v.url "
                    "AND p.checked_at = v.checked_at AND p.detail = 'принято 0, записано 0, отвергнуто 0')")


STEPS = (_history, _page_checks)
VERSION = len(STEPS)


def version(con):
    return con.execute("PRAGMA user_version").fetchone()[0]


def check(con):
    if version(con) > VERSION:
        raise sqlite3.DatabaseError("версия базы новее версии конвейера")


def apply(con, schema):
    check(con)
    for index in range(version(con), VERSION):
        STEPS[index](con, schema)
        con.execute(f"PRAGMA user_version = {index + 1}")
