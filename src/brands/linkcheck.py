"""Раз в неделю: живы ли ссылки на статьи и отчёты; мёртвая ссылка заменяется копией из Wayback Machine."""
from __future__ import annotations

import sqlite3

from brands import store
from brands.http import FetchError, Http
from brands.sources.girbo import PUBLISHER as GIRBO

WAYBACK = "https://archive.org/wayback/available"


def _snapshot(http: Http, url: str) -> str | None:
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
    query = ("SELECT id, url FROM source WHERE kind IN ('press', 'company_report') AND link_status != 'archived' "
             "AND publisher != ? AND id {} ? ORDER BY id LIMIT ?")
    after = int(store.meta_get(con, "linkcheck_after_id") or 0)
    rows = con.execute(query.format(">"), (GIRBO, after, limit)).fetchall()
    if len(rows) < limit:
        rows += con.execute(query.format("<="), (GIRBO, after, limit - len(rows))).fetchall()
    return rows


def run(con: sqlite3.Connection, http: Http, *, limit: int = 200) -> dict[str, int]:
    counts = {"checked": 0, "ok": 0, "archived": 0, "dead": 0}
    rows = _batch(con, limit)
    if rows:
        store.meta_set(con, "linkcheck_after_id", str(rows[-1]["id"]))
    for row in rows:
        counts["checked"] += 1
        try:
            alive = http.get(row["url"], robots=False).status < 400
        except FetchError:
            alive = False
        if alive:
            con.execute("UPDATE source SET link_status = 'ok' WHERE id = ?", (row["id"],))
            counts["ok"] += 1
            continue
        snapshot = _snapshot(http, row["url"])
        if snapshot:
            con.execute("UPDATE source SET link_status = 'archived', archive_url = ? WHERE id = ?",
                        (snapshot, row["id"]))
            counts["archived"] += 1
        else:
            con.execute("UPDATE source SET link_status = 'dead' WHERE id = ?", (row["id"],))
            counts["dead"] += 1
    return counts
