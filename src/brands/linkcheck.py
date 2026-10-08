"""Раз в неделю: живы ли ссылки на статьи и отчёты; мёртвая ссылка заменяется копией из Wayback Machine."""
from __future__ import annotations

import sqlite3

from brands.http import FetchError, Http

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


def run(con: sqlite3.Connection, http: Http, *, limit: int = 200) -> dict[str, int]:
    counts = {"checked": 0, "ok": 0, "archived": 0, "dead": 0}
    rows = con.execute("SELECT id, url FROM source WHERE kind IN ('press', 'company_report') "
                       "AND link_status != 'archived' ORDER BY id LIMIT ?", (limit,)).fetchall()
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
