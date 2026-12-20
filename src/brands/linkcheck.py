"""Раз в неделю: живы ли ссылки на статьи и отчёты; мёртвая ссылка заменяется копией из Wayback Machine."""
from __future__ import annotations

import sqlite3

from brands import store
from brands.http import FetchError, Http, RobotsDenied
from brands.sources.girbo import PUBLISHER as GIRBO

WAYBACK = "https://archive.org/wayback/available"


def _snapshot(http: Http, url: str) -> str | None:
    """Копия из Wayback. robots=False — адресное исключение для служебного API archive.org: сам источник
    спрашивается с robots.txt (run)."""
    try:
        fetched = http.get(WAYBACK, params={"url": url}, robots=False)
        if fetched.status != 200:
            return None
        closest = (fetched.json().get("archived_snapshots") or {}).get("closest") or {}
    except (FetchError, ValueError):
        return None
    return closest.get("url") if closest.get("available") else None


def _batch(con: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Следующие `limit` источников по кругу: продолжаем после последнего проверенного id. Пояснения ГИР БО не
    проверяются: проверка — это полная загрузка PDF до 18 МБ с сайта ФНС, а адрес документа там постоянный."""
    query = ("SELECT id, url FROM source WHERE kind IN ('press', 'company_report') "
             "AND publisher != ? AND id {} ? ORDER BY id LIMIT ?")
    after = int(store.meta_get(con, "linkcheck_after_id") or 0)
    rows = con.execute(query.format(">"), (GIRBO, after, limit)).fetchall()
    if len(rows) < limit:
        rows += con.execute(query.format("<="), (GIRBO, after, limit - len(rows))).fetchall()
    return rows


def run(con: sqlite3.Connection, http: Http, *, limit: int = 200) -> dict[str, int]:
    """blocked — robots.txt источника запрещает адрес или недоступен: статус ссылки не меняется, Wayback не
    спрашивается (запрет роботу — не признак мёртвой ссылки)."""
    counts = {"checked": 0, "ok": 0, "archived": 0, "dead": 0, "blocked": 0, "temporary": 0}
    for row in _batch(con, limit):
        counts["checked"] += 1
        counts[_check(con, http, row)] += 1
        # курсор — после проверки: упавший посреди пачки запуск продолжится с непроверенной ссылки, а не через круг
        store.meta_set(con, "linkcheck_after_id", str(row["id"]))
    return counts


def _check(con: sqlite3.Connection, http: Http, row: sqlite3.Row) -> str:
    try:
        status = http.get(row["url"]).status
    except RobotsDenied:
        return "blocked"
    except FetchError as exc:
        status = exc.status
    if status is not None and 200 <= status < 400:
        con.execute("UPDATE source SET link_status = 'ok', archive_url = NULL WHERE id = ?", (row["id"],))
        return "ok"
    if status not in (404, 410):
        return "temporary"
    snapshot = _snapshot(http, row["url"])
    if snapshot:
        con.execute("UPDATE source SET link_status = 'archived', archive_url = ? WHERE id = ?", (snapshot, row["id"]))
        return "archived"
    con.execute("UPDATE source SET link_status = 'dead' WHERE id = ?", (row["id"],))
    return "dead"
