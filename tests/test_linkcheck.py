import json

import httpx
import pytest

from brands import linkcheck, store
from brands.http import Http
from fakes import mock_http

ALIVE, DEAD_ARCHIVED, DEAD = "https://alive.example/a", "https://dead1.example/x", "https://dead2.example/y"
SNAPSHOT = "http://web.archive.org/web/20260101000000/https://dead1.example/x"


def wayback(url):
    return str(httpx.URL(linkcheck.WAYBACK, params={"url": url}))


@pytest.mark.parametrize("sources, limit", [(5, 2), (1, 200), (3, 3)])
def test_linkcheck_rotates_through_all_sources(con, tmp_path, sources, limit):
    urls = [f"https://site{i}.example/a" for i in range(sources)]
    for url in urls:
        store.add_source(con, url=url, kind="press", publisher="p", content=url.encode())
    seen: list[str] = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(str(req.url))
        return httpx.Response(200)

    http = Http(tmp_path / "c", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    for _ in range(3):
        assert linkcheck.run(con, http, limit=limit)["checked"] == min(sources, limit)
    assert seen == (urls * 3)[:3 * min(sources, limit)]


def test_crash_mid_batch_resumes_from_the_unchecked_link(con, tmp_path):
    # курсор писался до проверки пачки: упавший посреди неё запуск пропускал её остаток до следующего круга
    urls = [f"https://site{i}.example/a" for i in range(3)]
    for url in urls:
        store.add_source(con, url=url, kind="press", publisher="p", content=url.encode())
    seen: list[str] = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if str(req.url) == urls[1] and urls[1] not in seen:
            seen.append(urls[1])
            raise RuntimeError("сбой посреди пачки")
        seen.append(str(req.url))
        return httpx.Response(200)

    http = Http(tmp_path / "c", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        linkcheck.run(con, http, limit=3)
    assert linkcheck.run(con, http, limit=1)["checked"] == 1 and seen[-1] == urls[1]


def test_linkcheck_does_not_download_girbo_notes(con, tmp_path):
    # пояснения ГИР БО — PDF до 18 МБ на сайте ФНС: проверка ссылок не скачивает их каждую неделю
    store.add_source(con, url="https://bo.nalog.gov.ru/download/clarification/77", kind="company_report",
                     publisher="bo.nalog.gov.ru", content=b"%PDF", published_at="2025-12-31")
    store.add_source(con, url=ALIVE, kind="company_report", publisher="alive.example", content=b"x")
    seen: list[str] = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(str(req.url))
        return httpx.Response(200)

    http = Http(tmp_path / "c", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert linkcheck.run(con, http)["checked"] == 1 and seen == [ALIVE]


def test_linkcheck_marks_ok_archived_and_dead(con, tmp_path):
    for url in (ALIVE, DEAD_ARCHIVED, DEAD):
        store.add_source(con, url=url, kind="press", publisher="p", content=url.encode())
    store.add_source(con, url="https://egrul.nalog.ru/#inn=1", kind="registry", publisher="egrul", content=b"r")
    snap = {"archived_snapshots": {"closest": {"available": True, "url": SNAPSHOT}}}
    http = mock_http(tmp_path, {
        ALIVE: (200, b"ok", "text/html"),
        wayback(DEAD_ARCHIVED): (200, json.dumps(snap).encode(), "application/json"),
        wayback(DEAD): (200, b'{"archived_snapshots": {}}', "application/json"),
    })
    counts = linkcheck.run(con, http)
    assert counts == {"checked": 3, "ok": 1, "archived": 1, "dead": 1, "blocked": 0, "temporary": 0}
    rows = dict((r["url"], (r["link_status"], r["archive_url"])) for r in con.execute("SELECT * FROM source"))
    assert rows[DEAD_ARCHIVED] == ("archived", SNAPSHOT.replace("http:", "https:"))
    assert rows[DEAD] == ("dead", None) and rows[ALIVE] == ("ok", None)


def test_linkcheck_respects_robots_of_the_source(con, tmp_path):
    # запрет в robots.txt сайта компании — не мёртвая ссылка: страница и Wayback не спрашиваются, статус прежний
    store.add_source(con, url="https://closed.example/report", kind="company_report", publisher="closed.example",
                     content=b"x")
    seen: list[str] = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200)

    http = Http(tmp_path / "c", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    before = con.execute("SELECT link_status FROM source").fetchone()[0]
    counts = linkcheck.run(con, http)
    assert counts == {"checked": 1, "ok": 0, "archived": 0, "dead": 0, "blocked": 1, "temporary": 0}
    assert seen == ["https://closed.example/robots.txt"]
    assert con.execute("SELECT link_status FROM source").fetchone()[0] == before


@pytest.mark.parametrize("body", [b"[]", b"no JSON", b'{"archived_snapshots":{"closest":[]}}',
                                  b'{"archived_snapshots":{"closest":{"available":true,"url":"https://other/web/x"}}}'])
def test_temporary_wayback_failure_preserves_all_versions(con, tmp_path, body):
    for content in [b"first", b"second"]:
        store.add_source(con, url=DEAD, kind="press", publisher="p", content=content)
    con.execute("UPDATE source SET link_status='archived', archive_url=?", (SNAPSHOT,))
    http = mock_http(tmp_path, {wayback(DEAD): (200, body, "application/json")})
    counts = linkcheck.run(con, http)
    assert counts["checked"] == counts["temporary"] == 1
    assert con.execute("SELECT count(*) FROM source WHERE link_status='archived' AND archive_url=?",
                       (SNAPSHOT,)).fetchone()[0] == 2
