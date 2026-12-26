import datetime as dt
import hashlib
from pathlib import Path

import httpx
import pytest

import brands.http as bhttp
from brands import clock
from brands.http import FetchError, Http, Robots, RobotsDenied, extra_ca, ssl_context


def make(tmp_path, handler, intervals=None):
    slept: list[float] = []
    t = [100.0]

    def sleep(seconds):
        slept.append(seconds)
        t[0] += seconds

    http = Http(tmp_path / "cache", intervals or {"default": 0.0}, transport=httpx.MockTransport(handler),
                sleep=sleep, monotonic=lambda: t[0])
    return http, slept


def ok(text=b"x"):
    return lambda req: httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, content=text)


def test_cache_until_expired(tmp_path):
    calls = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls.append(str(req.url))
        return httpx.Response(200, content=b"hello", headers={"content-type": "text/plain; charset=utf-8"})

    http, _ = make(tmp_path, handler)
    a = http.get("https://example.com/a", max_age_days=1)
    b = http.get("https://example.com/a", max_age_days=1)
    assert a.text() == "hello" and b.from_cache and len(calls) == 1
    clock.set_now(clock.now() + dt.timedelta(days=2))
    c = http.get("https://example.com/a", max_age_days=1)
    assert not c.from_cache and len(calls) == 2


def test_failed_cache_write_keeps_the_previous_pair(tmp_path, monkeypatch):
    # тело и описание пишутся через временное имя: сбой посреди записи не оставляет новое тело при старом описании
    bodies = [b"old", b"new"]
    http, _ = make(tmp_path, lambda req: httpx.Response(200, content=bodies.pop(0)))
    first = http.get("https://example.com/a", max_age_days=1, robots=False)
    clock.set_now(clock.now() + dt.timedelta(days=2))

    def full_disk(self, target):
        raise OSError("диск полон")

    monkeypatch.setattr(Path, "replace", full_disk)
    with pytest.raises(OSError):
        http.get("https://example.com/a", max_age_days=1, robots=False)
    monkeypatch.undo()
    cached = http._cache_read("https://example.com/a", max_age_days=3)
    assert (cached.content, cached.fetched_at) == (b"old", first.fetched_at)


def test_new_body_under_old_description_is_not_served_from_cache(tmp_path, monkeypatch):
    # сбой между записью тела и описания: новое тело под старой датой ушло бы в source как свежий ответ
    bodies = [b"old", b"new"]
    http, _ = make(tmp_path, lambda req: httpx.Response(200, content=bodies.pop(0)))
    http.get("https://example.com/a", max_age_days=1, robots=False)
    clock.set_now(clock.now() + dt.timedelta(days=2))
    replace, calls = Path.replace, []

    def crash_on_description(self, target):
        calls.append(target)
        if str(target).endswith(".json"):
            raise OSError("процесс убит")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", crash_on_description)
    with pytest.raises(OSError):
        http.get("https://example.com/a", max_age_days=1, robots=False)
    monkeypatch.undo()
    assert [Path(c).suffix for c in calls] == [".body", ".json"]
    assert http._cache_read("https://example.com/a", max_age_days=3) is None


def test_text_with_unknown_charset_falls_back_to_utf8():
    fetched = bhttp.Fetched("https://x.ru/", 200, "Магнит".encode(), "text/html; charset=x-unknown", "", False)
    assert fetched.text() == "Магнит"  # LookupError из decode уронил бы шаг shelf


def test_keep_filters_body_before_cache_and_return(tmp_path):
    http, _ = make(tmp_path, ok(b"keep-this|secret"))
    keep = lambda body: body.split(b"|")[0]  # noqa: E731
    fresh = http.get("https://example.com/a", max_age_days=1, keep=keep)
    cached = http.get("https://example.com/a", max_age_days=1, keep=keep)
    assert fresh.content == cached.content == b"keep-this" and cached.from_cache
    assert [p.read_bytes() for p in (tmp_path / "cache").rglob("*.body")] == [b"keep-this"]


def test_keep_applies_to_body_cached_before_filter(tmp_path):
    http, _ = make(tmp_path, ok(b"keep-this|secret"))
    http.get("https://example.com/a", max_age_days=1)  # кеш, записанный до появления фильтра
    cached = http.get("https://example.com/a", max_age_days=1, keep=lambda body: body.split(b"|")[0])
    assert cached.from_cache and cached.content == b"keep-this"


def test_empty_filter_removes_old_cache_before_failed_refetch(tmp_path):
    replies = iter([httpx.Response(200, content=b"private"), httpx.Response(501)])
    client, _ = make(tmp_path, lambda req: next(replies))
    url = "https://example.com/old"
    client.get(url, max_age_days=1, robots=False)
    assert client.get(url, max_age_days=1, robots=False, keep=lambda body: b"").status == 501
    assert not any(path.exists() for path in client._cache_paths(url))


def test_pause_between_requests_to_same_host(tmp_path):
    http, slept = make(tmp_path, ok(), {"default": 0.0, "example.com": 3.0})
    http.get("https://example.com/a", robots=False)
    http.get("https://example.com/b", robots=False)
    assert slept == [3.0]


def test_retry_on_503(tmp_path):
    responses = [httpx.Response(503), httpx.Response(200, content=b"ok")]
    http, slept = make(tmp_path, lambda req: responses.pop(0))
    assert http.get("https://example.com/a", robots=False).status == 200
    assert 5.0 in slept


def test_gives_up_after_retries(tmp_path):
    http, _ = make(tmp_path, lambda req: httpx.Response(503))
    with pytest.raises(FetchError):
        http.get("https://example.com/a", robots=False)


def test_robots_disallow(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, content=b"x")

    http, _ = make(tmp_path, handler)
    assert http.get("https://example.com/public").status == 200
    with pytest.raises(FetchError, match="robots"):
        http.get("https://example.com/private/x")


@pytest.mark.parametrize("rules, path, allowed", [
    # шаблоны из robots.txt сетей (проба 2026-10-21): urllib.robotparser их не понимал и разрешал всё
    ("Disallow: /*?", "/category/a?page=2", False), ("Disallow: /*?", "/category/a", True),          # Metro
    ("Disallow: */?*", "/catalog/?sort=1", False),                                                  # «ВкусВилл»
    ("Disallow: /catalog/*?sort=", "/catalog/milk?sort=price", False),                              # «Глобус»
    ("Disallow: /catalog/*?sort=", "/catalog/milk?page=2", True),
    ("Disallow: /*&page=1$", "/catalog/milk?shopCode=1&page=1", False),                             # «Магнит»
    ("Disallow: /*&page=1$", "/catalog/milk?shopCode=1&page=12", True),
    ("Disallow: *a=", "/catalog/milk?shopCode=1&shopType=6&page=2", True),
    # самое длинное совпадение, а не первое; при равной длине — Allow
    ("Disallow: /private/\nAllow: /private/open", "/private/open/1", True),
    ("Allow: /\nDisallow: /private/", "/private/x", False),
    ("Disallow: /a\nAllow: /a", "/a", True),
    ("Disallow:", "/a", True),
    # сравнение по октетам: кириллица и %XX незарезервированных символов (RFC 9309, 2.2.2)
    ("Disallow: /%D0%BC", "/м", False), ("Disallow: /foo/%62%61%7A", "/foo/baz", False),
])
def test_robots_rules(rules, path, allowed):
    assert Robots(f"User-agent: *\n{rules}\n", "ktovladeet-bot").allowed(f"https://x.ru{path}") is allowed


def test_robots_groups():
    text = ("\ufeffUser-agent: *\nDisallow: /\n\n"
            "User-agent: KtoVladeet-Bot/0.1\nDisallow: /a\nHost: x.ru\n\n"
            "User-agent: other\nUser-agent: ktovladeet-bot\nDisallow: /b\n")
    robots = Robots(text, "ktovladeet-bot")
    # группы с именем робота сливаются, группа «*» тогда не действует
    assert [robots.allowed(f"https://x.ru/{p}") for p in ("a", "b", "c")] == [False, False, True]
    assert not Robots(text, "other-bot").allowed("https://x.ru/c")
    # имя робота сравнивается целиком: группа «bot» не для ktovladeet-bot (urllib.robotparser искал подстроку)
    assert not Robots("User-agent: bot\nAllow: /\n\nUser-agent: *\nDisallow: /\n", "ktovladeet-bot").allowed("https://x.ru/")


def test_unreachable_robots_closes_the_host_for_this_run(tmp_path):
    """RFC 9309, 2.3.1.4: robots.txt отвечает 5xx — сайт считается закрытым целиком (404 — запретов нет)."""
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(503) if req.url.path == "/robots.txt" else httpx.Response(200, content=b"x")

    http, _ = make(tmp_path, handler)
    for _ in range(2):
        with pytest.raises(RobotsDenied, match="недоступен"):
            http.get("https://example.com/page")
    # страница не запрошена ни разу, а robots.txt до конца запуска повторно не спрашивается
    assert "/page" not in calls and calls.count("/robots.txt") == len(bhttp.BACKOFF)


@pytest.mark.parametrize("status", [501, 505])
def test_any_5xx_robots_closes_the_host(tmp_path, status):
    # 501 и 505 не повторяются (их нет в RETRY_STATUSES), но robots.txt они так же не дают — хост закрыт
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(status) if req.url.path == "/robots.txt" else httpx.Response(200, content=b"x")

    http, _ = make(tmp_path, handler)
    with pytest.raises(RobotsDenied, match="недоступен"):
        http.get("https://example.com/page")
    assert calls == ["/robots.txt"]


def test_404_is_returned(tmp_path):
    http, _ = make(tmp_path, lambda req: httpx.Response(404))
    assert http.get("https://example.com/missing", robots=False).status == 404


def test_download(tmp_path):
    http, _ = make(tmp_path, ok(b"a,b\n1,2\n"))
    path = http.download("https://example.com/f.csv", tmp_path / "out" / "f.csv")
    assert path.read_bytes() == b"a,b\n1,2\n"


class CutStream(httpx.SyncByteStream):
    """Тело, которое сервер обрывает: первый кусок, затем разрыв соединения (так fsa.gov.ru рвёт выпуски на ~1 ГБ)."""

    def __init__(self, size: int):
        self.size = size

    def __iter__(self):
        yield b"x" * self.size
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")


def http_with_stream(tmp_path, cut_after: int) -> Http:
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, stream=CutStream(cut_after))
    return make(tmp_path, handler)[0]


def test_download_connection_error_is_a_fetch_error(tmp_path):
    # тайм-аут до тела ответа — тот же сбой загрузки: шаг пропускает выпуск, а не падает целиком
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectTimeout("timed out", request=req)
    http, _ = make(tmp_path, handler)
    with pytest.raises(FetchError):
        http.download("https://fsa.gov.ru/opendata/x.7z", tmp_path / "x.7z")
    assert not list(tmp_path.glob("x.7z*"))


def test_download_cut_stream_raises_fetch_error_and_leaves_no_part(tmp_path):
    http = http_with_stream(tmp_path, cut_after=1 << 20)   # 200, затем обрыв
    with pytest.raises(FetchError):
        http.download("https://fsa.gov.ru/opendata/x.7z", tmp_path / "x.7z")
    assert not list(tmp_path.glob("x.7z*"))


@pytest.mark.parametrize("failure", ["404", "503", "robots", "write"])
def test_download_failure_cleans_old_or_new_part_without_replacing_destination(tmp_path, monkeypatch, failure):
    dest = tmp_path / "x.7z"
    dest.write_bytes(b"previous")
    part = tmp_path / "x.7z.part"
    part.write_bytes(b"interrupted download")

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /" if failure == "robots" else "")
        return httpx.Response(int(failure) if failure.isdigit() else 200, content=b"next")

    if failure == "write":
        real_open = Path.open

        def fail_open(self, *args, **kwargs):
            if self == part and args == ("wb",):
                raise OSError("disk full")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", fail_open)
    http, _ = make(tmp_path, handler)
    with pytest.raises(OSError if failure == "write" else (FetchError, RobotsDenied)):
        http.download("https://example.com/x.7z", dest)
    assert dest.read_bytes() == b"previous" and not part.exists()


def redirecting(calls, robots_b: str | None = None):
    """a.example/start → 302 → b.example/target; robots.txt у a нет, у b — robots_b (None — тоже нет)."""
    def handler(req):
        calls.append((req.url.host, req.url.path, req.headers.get("cookie")))
        if req.url.path == "/robots.txt":
            if req.url.host == "b.example" and robots_b is not None:
                return httpx.Response(200, text=robots_b)
            return httpx.Response(404)
        if req.url.host == "a.example":
            return httpx.Response(302, headers={"location": "https://b.example/target"})
        return httpx.Response(200, content=b"there")
    return handler


def test_redirect_asks_robots_of_the_host_it_leads_to(tmp_path):
    """По перенаправлению клиент идёт сам: robots.txt нового хоста спрашивается так же, как у исходного адреса."""
    calls = []
    http, _ = make(tmp_path, redirecting(calls, "User-agent: *\nDisallow: /\n"))
    with pytest.raises(RobotsDenied, match="b.example/target"):
        http.get("https://a.example/start")
    assert ("b.example", "/target", None) not in calls and ("b.example", "/robots.txt", None) in calls
    with pytest.raises(RobotsDenied, match="b.example/target"):
        http.download("https://a.example/start", tmp_path / "out" / "f.bin")
    assert not (tmp_path / "out" / "f.bin").exists() and "/target" not in [path for _, path, _ in calls]


def test_allowed_redirect_is_followed_without_own_cookie(tmp_path):
    calls = []
    http, _ = make(tmp_path, redirecting(calls))
    fetched = http.get("https://a.example/start", headers={"Cookie": "shopCode=1"})
    assert (fetched.status, fetched.content, fetched.url) == (200, b"there", "https://a.example/start")
    # свой Cookie уходит только исходному хосту — как при переходе самого httpx
    assert ("a.example", "/start", "shopCode=1") in calls and ("b.example", "/target", None) in calls
    assert http.download("https://a.example/start", tmp_path / "f.bin").read_bytes() == b"there"


def test_redirect_to_closed_path_of_the_same_host_and_endless_redirects(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        target = "/private/x" if req.url.path == "/open" else req.url.path + "x"
        return httpx.Response(301, headers={"location": target})

    http, _ = make(tmp_path, handler)
    with pytest.raises(RobotsDenied, match="/private/x"):
        http.get("https://example.com/open")
    with pytest.raises(FetchError, match="перенаправлений"):
        http.get("https://example.com/loop")


def test_post_json(tmp_path):
    seen = {}

    def handler(req):
        seen["body"] = req.content
        return httpx.Response(200, json={"ok": True})

    http, _ = make(tmp_path, handler)
    assert http.post_json("https://api.example.com/x", {"a": 1}).json() == {"ok": True}
    assert b'"a"' in seen["body"]


FAKE_DER = b"fake-der"


def test_extra_ca_downloaded_once_then_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(bhttp, "EXTRA_CA_SHA256", hashlib.sha256(FAKE_DER).hexdigest())
    calls = []

    def fetch(url):
        calls.append(url)
        return FAKE_DER

    assert extra_ca(tmp_path, fetch) == FAKE_DER
    assert extra_ca(tmp_path, fetch) == FAKE_DER
    assert calls == [bhttp.EXTRA_CA_URL]


def test_extra_ca_rejects_wrong_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(bhttp, "EXTRA_CA_SHA256", hashlib.sha256(FAKE_DER).hexdigest())
    with pytest.raises(FetchError, match="SHA-256"):
        extra_ca(tmp_path, lambda url: b"other")
    assert not list(tmp_path.rglob("*.der"))


@pytest.mark.live
def test_trusts_intermediate_that_rospatent_omits(tmp_path):
    # rospatent.gov.ru отдаёт только свой сертификат без промежуточного GlobalSign (проверено 2026-10-08);
    # в git его нет — качается с адреса AIA.
    names = {dict(x[0] for x in c["subject"]).get("commonName") for c in ssl_context(tmp_path).get_ca_certs()}
    assert "GlobalSign GCC R3 DV TLS CA 2020" in names


def test_text_uses_declared_charset(tmp_path):
    body = "Привет".encode("cp1251")
    http, _ = make(tmp_path, lambda req: httpx.Response(200, content=body,
                                                         headers={"content-type": "text/html;charset=windows-1251"}))
    assert http.get("https://example.com/", robots=False).text() == "Привет"


def test_ca_outage_is_local_to_rospatent(tmp_path, monkeypatch):
    def offline(url):
        raise FetchError("offline")

    monkeypatch.setattr(bhttp, "_fetch_ca", offline)
    http = Http(tmp_path, {})
    try:
        assert http._client_for("https://bo.nalog.gov.ru/") is http._client
        with pytest.raises(FetchError, match="offline"):
            http._client_for("https://rospatent.gov.ru/")
    finally:
        http.close()


@pytest.mark.parametrize("target", ["http://example.com/plain", "https://127.0.0.1/", "https://[::1]/",
                                    "https://10.1.1.1/", "https://169.254.169.254/", "https://x.example:8443/",
                                    "https://x.example:abc/", "https://x.example:65536/"])
def test_redirect_policy_covers_robots_and_downloads(tmp_path, target):
    for start in ["/robots.txt", "/file"]:
        def handler(req):
            assert req.url.host == "example.com" and req.url.scheme == "https"
            return httpx.Response(302, headers={"location": target}) if req.url.path == start else httpx.Response(404)

        client, _ = make(tmp_path, handler)
        for fetch in [client.get, client.head, lambda url: client.download(url, tmp_path / "output")]:
            with pytest.raises(FetchError):
                fetch("https://example.com/file")


def test_robots_per_origin_and_head_fallback(tmp_path):
    methods = []

    def handler(req):
        methods.append((req.url.scheme, req.url.path, req.method))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /" if req.url.scheme == "http" else "")
        return httpx.Response(405 if req.method == "HEAD" else 200)

    client, _ = make(tmp_path, handler)
    with pytest.raises(RobotsDenied):
        client.head("http://site.example/report")
    assert client.head("https://site.example/report") == 200
    assert [r[2] for r in methods] == ["GET", "GET", "HEAD", "GET"]


def test_read_limits_and_empty_filtered_refresh(tmp_path, monkeypatch):
    client, _ = make(tmp_path, ok(b"12345"))
    url = "https://example.com/page"
    client.get(url, max_age_days=1)
    assert not client.get(url, max_age_days=0, keep=lambda body: b"").content
    assert client.get(url, max_age_days=1).content == b"12345"
    monkeypatch.setattr(bhttp, "MAX_PAGE", 4)
    with pytest.raises(FetchError, match="размер"):
        client.get(url)


def test_ttl_removes_expired_cache_and_reports_only_counts(tmp_path):
    import os

    client, _ = make(tmp_path, ok(b"123456789012"))
    for name in ("old", "new"):
        url = f"https://example.com/{name}"
        client.get(url, max_age_days=1)
        at = clock.now().timestamp() - (36 * 86400 if name == "old" else 0)
        for file in client._cache_paths(url):
            os.utime(file, (at, at))
    assert client.maintain(35) == {"removed": 2, "leaks": 1, "errors": 0}


def test_compressed_response_is_limited_after_decoding(tmp_path, monkeypatch):
    import gzip

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield gzip.compress(b"x" * 2048)

    client, _ = make(tmp_path, lambda req: httpx.Response(200, stream=Body(), headers={"Content-Encoding": "gzip"}))
    assert len(client.get("https://example.com/doc", robots=False).content) == 2048
    monkeypatch.setattr(bhttp, "MAX_PAGE", 128)
    with pytest.raises(FetchError):
        client.get("https://example.com/doc", robots=False)
