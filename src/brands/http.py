"""HTTP с вежливостью: пауза между запросами к хосту, robots.txt, повторы, дисковый кеш."""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import ipaddress
import socket
import zlib
import os
import re
import ssl
import string
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote, urlsplit

import certifi
import httpx

from brands import clock
from brands.fsutil import write_atomic

USER_AGENT = "ktovladeet-bot/0.1 (+https://ktovladeet.ru/about/)"
ROBOTS_AGENT = "ktovladeet-bot"
RETRY_STATUSES = {429, 500, 502, 503, 504}
BACKOFF = (0.0, 5.0, 20.0)
MAX_REDIRECTS = 10
MAX_PAGE = 8 << 20
MAX_DOCUMENT = 200 << 20
MAX_DOWNLOAD = 8 << 30
HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}  # перенаправлений подряд у одного запроса
# Промежуточный сертификат, которого rospatent.gov.ru не отдаёт в цепочке. В git его нет (сторож ночного
# пуша блокирует *.pem): качается с адреса AIA и сверяется с отпечатком, копия — в кеше.
EXTRA_CA_URL = "http://secure.globalsign.com/cacert/gsgccr3dvtlsca2020.crt"
# SHA-256 от DER: GlobalSign GCC R3 DV TLS CA 2020 (корень GlobalSign Root CA - R3), действует до 2029-03-18.
EXTRA_CA_SHA256 = "762538439509c411c437d3c567563e1378671281fc4a1464add031870843676e"


class FetchError(RuntimeError):
    """Сбой запроса. После повторов 429/5xx — статус и начало тела последнего ответа (по ним видна, например,
    проверка браузера Cloudflare с кодом 503); у остальных сбоев status None, body пусто."""

    def __init__(self, message: str, *, status: int | None = None, body: bytes = b""):
        super().__init__(message)
        self.status = status
        self.body = body


class RobotsDenied(FetchError):
    """robots.txt сайта запрещает адрес или сам недоступен — в этом запуске адрес не запрашивается."""


@contextmanager
def temporary_download(http, url: str, filename: str):
    """Исходник с персональными данными живёт только в закрытом временном каталоге."""
    # На Debian архивы превышают гигабайт, поэтому используем дисковый /var/tmp из PrivateTmp юнита.
    disk_tmp = "/var/tmp" if os.name == "posix" and Path("/var/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="brands-registry-", dir=disk_tmp) as directory:
        yield http.download(url, Path(directory) / filename)


def remove_legacy_downloads(directory: Path, pattern: str) -> None:
    for path in directory.glob(pattern):
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)


_ASCII = "".join(chr(i) for i in range(33, 127))
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")


def _octets(path: str) -> str:
    """Путь для сравнения по RFC 9309, 2.2.2: не-ASCII — в %XX (UTF-8), %XX незарезервированного символа — сам символ."""
    def unescape(m: re.Match) -> str:
        char = chr(int(m.group(1), 16))
        return char if char in _UNRESERVED else f"%{m.group(1).upper()}"
    return _ESCAPE.sub(unescape, quote(path, safe=_ASCII))


class Robots:
    """robots.txt по RFC 9309 (urllib.robotparser не понимает `*` и `$` и берёт первое совпавшее правило). Действуют
    группы с именем робота — несколько групп сливаются, — а без них группы `*`. Из правил, совпавших с началом пути и
    запроса адреса, действует самое длинное, при равной длине — Allow; `*` — любые символы, `$` в конце — конец адреса."""

    def __init__(self, text: str, agent: str):
        groups: list[tuple[set[str], list[tuple[int, bool, re.Pattern]]]] = []
        rules_seen = True  # строка user-agent после правил (или первая в файле) открывает новую группу
        for line in text.lstrip("\ufeff").splitlines():
            key, sep, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep:
                continue
            if key == "user-agent":
                if rules_seen:
                    groups.append((set(), []))
                    rules_seen = False
                token = re.match(r"\*|[A-Za-z_-]+", value)
                groups[-1][0].add(token.group(0).lower() if token else "")
            elif key in ("allow", "disallow") and groups:
                rules_seen = True
                if value:  # пустой Disallow ничего не запрещает
                    pattern = _octets(value)
                    body, end = (pattern[:-1], r"\Z") if pattern.endswith("$") else (pattern, "")
                    regex = re.compile(".*".join(map(re.escape, body.split("*"))) + end, re.DOTALL)
                    groups[-1][1].append((len(pattern), key == "allow", regex))
        mine = [rules for agents, rules in groups if agent.lower() in agents]
        self.rules = [r for rules in mine or [rules for agents, rules in groups if "*" in agents] for r in rules]

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        path = _octets(parts.path or "/") + (f"?{_octets(parts.query)}" if parts.query else "")
        best = max(((length, allow) for length, allow, regex in self.rules if regex.match(path)), default=None)
        return best is None or best[1]


def extra_ca(cache_dir: Path, fetch: Callable[[str], bytes] | None = None) -> bytes:
    """DER промежуточного сертификата: из кеша, иначе с адреса AIA. Чужой отпечаток — отказ."""
    path = cache_dir / "ca" / f"{EXTRA_CA_SHA256}.der"
    if path.is_file():
        der = path.read_bytes()
        if hashlib.sha256(der).hexdigest() == EXTRA_CA_SHA256:
            return der
    der = (fetch or _fetch_ca)(EXTRA_CA_URL)
    if hashlib.sha256(der).hexdigest() != EXTRA_CA_SHA256:
        raise FetchError(f"{EXTRA_CA_URL}: отпечаток SHA-256 не совпал — сертификат не принят")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, der)
    return der


def _public(url: str, *, resolve: bool = True):
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if not host or parts.scheme not in ("http", "https") or parts.username is not None or "\\" in parts.netloc:
            raise FetchError("недопустимый адрес источника")
        port = parts.port
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            if host.rstrip(".").lower() == "localhost":
                raise FetchError("локальный адрес источника")
            if not resolve:
                return
            addresses = [ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
            raise FetchError("непубличный адрес источника")
    except (OSError, ValueError) as exc:
        raise FetchError("адрес источника не разрешён") from exc


def _redirect(url, resp):
    target = str(resp.next_request.url)
    try:
        dest = urlsplit(target)
        port = dest.port
    except ValueError as exc:
        raise FetchError("некорректный адрес перенаправления") from exc
    if (dest.scheme not in ("http", "https") or port not in (None, 443 if dest.scheme == "https" else 80)
            or urlsplit(url).scheme == "https" and dest.scheme != "https"):
        raise FetchError("недопустимая схема или порт перенаправления")
    return target


def _chunks(response, limit, deadline, monotonic):
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in ("identity", "gzip", "deflate"):
        raise FetchError("неподдерживаемое сжатие ответа")
    decoder = None if encoding == "identity" else zlib.decompressobj(31 if encoding == "gzip" else 15)
    buffered = response.is_stream_consumed
    length = response.headers.get("content-length", "")
    if re.fullmatch(r"[0-9]+", length) and (len(length) > 16 or int(length) > limit):
        raise FetchError("превышен размер ответа")
    chunks = [response.content] if buffered else response.iter_raw()
    remaining = wire_remaining = limit
    try:
        for chunk in chunks:
            wire_remaining -= len(chunk)
            if wire_remaining < 0:
                raise FetchError("превышен размер ответа")
            if monotonic() > deadline:
                raise FetchError("истекло время загрузки")
            if decoder and not buffered:
                chunk = decoder.decompress(chunk, min(remaining + 1, 16 << 20))
                if decoder.unconsumed_tail or decoder.unused_data:
                    raise FetchError("превышен предел распаковки")
            remaining -= len(chunk)
            if remaining < 0:
                raise FetchError("превышен размер ответа")
            yield chunk
        if decoder and not buffered and not decoder.eof:
            raise FetchError("обрыв сжатого ответа")
    except zlib.error as exc:
        raise FetchError("повреждён сжатый ответ") from exc


def _fetch_ca(url: str) -> bytes:
    _public(url)
    try:
        with httpx.stream("GET", url, timeout=60, follow_redirects=False, headers=HEADERS) as resp:
            if resp.status_code != 200:
                raise FetchError(f"{url}: HTTP {resp.status_code}")
            return b"".join(_chunks(resp, 65536, time.monotonic() + 60, time.monotonic))
    except httpx.RequestError as exc:
        raise FetchError(f"{url}: {exc}") from exc


@functools.cache
def ssl_context(cache_dir: Path) -> ssl.SSLContext:
    """Корни certifi + промежуточный сертификат, который rospatent.gov.ru не отдаёт."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cadata=extra_ca(cache_dir))
    return ctx


@dataclass(frozen=True)
class Fetched:
    url: str
    status: int
    content: bytes
    content_type: str
    fetched_at: str
    from_cache: bool

    def text(self, encoding: str | None = None) -> str:
        try:
            return self.content.decode(encoding or _charset(self.content_type) or "utf-8", errors="replace")
        except LookupError:  # неизвестная кодировка в заголовке — как в pagetext._decode
            return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content)


def _charset(content_type: str) -> str | None:
    for part in content_type.split(";"):
        part = part.strip().lower()
        if part.startswith("charset="):
            return part.split("=", 1)[1].strip()
    return None


class Http:
    def __init__(self, cache_dir: Path, intervals: dict[str, float], *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        self.cache_dir = cache_dir
        self.intervals = intervals
        self._sleep = sleep
        self._monotonic = monotonic
        self._last: dict[str, float] = {}
        # origin → правила; None — запретов нет (robots.txt не найден); строка — robots.txt недоступен, причина
        self._robots: dict[tuple, Robots | str | None] = {}
        self._transport = transport
        self._client = httpx.Client(follow_redirects=False, timeout=60, headers=HEADERS,
                                    transport=transport)
        self._rospatent: httpx.Client | None = None

    def _client_for(self, url: str) -> httpx.Client:
        parts = urlsplit(url)
        if self._transport is not None or parts.scheme != "https" or parts.hostname != "rospatent.gov.ru":
            return self._client
        if self._rospatent is None:
            self._rospatent = httpx.Client(follow_redirects=False, timeout=60, headers=HEADERS,
                                           verify=ssl_context(self.cache_dir))
        return self._rospatent

    def close(self) -> None:
        self._client.close()
        if self._rospatent is not None:
            self._rospatent.close()

    def get(self, url: str, *, params: dict | None = None, max_age_days: float | None = None, robots: bool = True,
            headers: dict | None = None, keep: Callable[[bytes], bytes] | None = None) -> Fetched:
        """keep — что оставить от тела: применяется до записи в кеш и к телу из кеша (в том числе записанному до
        фильтра), так что свежий и закешированный ответы одинаковы — и их sha256 в source тоже. Поэтому keep обязан
        быть идемпотентным; полное тело в кеш не пишется — в нём бывают отзывы и ФИО."""
        full = str(httpx.URL(url, params=params)) if params else url
        if max_age_days is not None and max_age_days > 0:
            cached = self._cache_read(full, max_age_days)
            if cached and cached.content:
                if keep:
                    clean = keep(cached.content)
                    if clean != cached.content:
                        cached = replace(cached, content=clean)
                        self._cache_write(cached)
                if cached.content:
                    return cached
        resp = self._follow(full, headers, robots=robots)
        fetched = Fetched(full, resp.status_code, keep(resp.content) if keep else resp.content,
                          resp.headers.get("content-type", ""), clock.now_iso(), False)
        if max_age_days is not None and resp.status_code == 200:
            self._cache_write(fetched)
        return fetched

    def post_json(self, url: str, payload: dict, *, headers: dict | None = None, gateway: bool = False) -> Fetched:
        resp = self._request("POST", url, json=payload, headers=headers, gateway=gateway)
        return Fetched(url, resp.status_code, resp.content, resp.headers.get("content-type", ""), clock.now_iso(),
                       False)

    def post_form(self, url: str, data: dict, *, headers: dict | None = None) -> Fetched:
        """POST формы (application/x-www-form-urlencoded); как post_json — без кеша."""
        resp = self._request("POST", url, data=data, headers=headers)
        return Fetched(url, resp.status_code, resp.content, resp.headers.get("content-type", ""), clock.now_iso(),
                       False)

    def download(self, url: str, dest: Path) -> Path:
        """Файл на диск. robots.txt спрашивается у адреса и у каждого адреса, куда ведёт перенаправление."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        deadline = self._monotonic() + 3600
        tmp = dest.with_name(dest.name + ".part")
        try:
            for _ in range(MAX_REDIRECTS + 1):
                if not self._allowed(url):
                    raise RobotsDenied(f"robots.txt запрещает {url}")
                _public(url, resolve=self._transport is None)
                self._wait(urlsplit(url).hostname or "")
                try:
                    with self._client_for(url).stream("GET", url, timeout=600, follow_redirects=False) as resp:
                        if resp.next_request is not None:
                            url = _redirect(url, resp)
                            continue
                        if resp.status_code != 200:
                            raise FetchError(f"{url}: HTTP {resp.status_code}")
                        with tmp.open("wb") as fh:
                            for chunk in _chunks(resp, MAX_DOWNLOAD, deadline, self._monotonic):
                                fh.write(chunk)
                except (httpx.HTTPError, httpx.InvalidURL) as exc:  # нет соединения или сервер оборвал тело
                    raise FetchError(f"{url}: обрыв загрузки ({type(exc).__name__})") from exc
                tmp.replace(dest)
                return dest
            raise FetchError(f"{url}: больше {MAX_REDIRECTS} перенаправлений подряд")
        finally:
            tmp.unlink(missing_ok=True)

    def head(self, url: str) -> int:
        try:
            status = self._follow(url, None, method="HEAD", probe=True).status_code
            if status not in (403, 405, 501):
                return status
        except RobotsDenied:
            raise
        except FetchError:
            pass
        return self._follow(url, None, probe=True).status_code

    def _follow(self, url: str, headers: dict | None, *, robots=True, method="GET", probe=False,
                limit=None) -> httpx.Response:
        deadline = self._monotonic() + 240
        for _ in range(MAX_REDIRECTS + 1):
            if robots and not self._allowed(url):
                raise RobotsDenied(f"robots.txt запрещает {url}")
            resp = self._request(method, url, headers=headers, probe=probe, limit=limit, deadline=deadline)
            if resp.next_request is None:
                return resp
            url = _redirect(url, resp)
            headers = {k: v for k, v in (headers or {}).items() if k.lower() not in ("cookie", "authorization")}
        raise FetchError(f"{url}: больше {MAX_REDIRECTS} перенаправлений подряд")

    def _request(self, method: str, url: str, *, gateway=False, probe=False, limit=None,
                 deadline=None, **kwargs) -> httpx.Response:
        deadline = deadline or self._monotonic() + 240
        host = urlsplit(url).hostname or ""
        resp = None
        for attempt, pause in enumerate(BACKOFF):
            if pause:
                self._sleep(pause)
            self._wait(host)
            try:
                if not gateway:
                    _public(url, resolve=self._transport is None)
                if self._monotonic() > deadline:
                    raise FetchError("истекло время запроса")
                with self._client_for(url).stream(method, url, **kwargs) as stream:
                    content_type = stream.headers.get("content-type", "").split(";")[0].lower()
                    large = content_type in ("application/pdf", "application/zip", "application/octet-stream")
                    size = limit or (MAX_DOCUMENT if large else MAX_PAGE)
                    body = b"" if probe or stream.next_request else b"".join(
                        _chunks(stream, size, deadline, self._monotonic))
                    resp = httpx.Response(stream.status_code, content=body,
                                          headers={"content-type": stream.headers.get("content-type", "")})
                    resp.next_request = stream.next_request
            except httpx.TransportError as exc:
                if attempt == len(BACKOFF) - 1:
                    raise FetchError(f"{url}: {exc}") from exc
                continue
            except (httpx.RequestError, httpx.InvalidURL) as exc:  # редирект по кругу, битое сжатие — повтор не поможет
                raise FetchError(f"{url}: {exc}") from exc
            if resp.status_code not in RETRY_STATUSES:
                return resp
        if resp is None:
            raise FetchError(f"{url}: HTTP ?")
        raise FetchError(f"{url}: HTTP {resp.status_code}", status=resp.status_code, body=resp.content[:20000])

    def _wait(self, host: str) -> None:
        interval = self.intervals.get(host, self.intervals.get("default", 1.0))
        last = self._last.get(host)
        if last is not None:
            delta = self._monotonic() - last
            if delta < interval:
                self._sleep(interval - delta)
        self._last[host] = self._monotonic()

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.hostname or ""
        origin = parts.scheme.lower(), host.lower(), parts.port
        if origin not in self._robots:
            parser = None
            try:
                resp = self._follow(f"{parts.scheme}://{parts.netloc}/robots.txt", None, robots=False, limit=1 << 20)
            except FetchError as exc:
                # RFC 9309, 2.3.1.4: robots.txt недоступен (5xx, сбой сети) — сайт считается закрытым целиком;
                # «запретов нет» — только при 4xx. Следующий запуск спросит robots.txt заново.
                parser = str(exc)
            else:
                if 500 <= resp.status_code < 600:  # 5xx без повторов (501, 505…) — так же недоступен
                    parser = f"{parts.scheme}://{parts.netloc}/robots.txt: HTTP {resp.status_code}"
                elif resp.status_code == 200:
                    parser = Robots(resp.text, ROBOTS_AGENT)
            self._robots[origin] = parser
        parser = self._robots[origin]
        if isinstance(parser, str):
            raise RobotsDenied(f"robots.txt недоступен, {url} не запрашивается ({parser})")
        return True if parser is None else parser.allowed(url)

    def maintain(self, days: int) -> dict[str, int]:
        from brands.persons import find_leaks

        counts = {"removed": 0, "leaks": 0, "errors": 0}
        root = self.cache_dir / "http"
        cutoff = clock.now().timestamp() - days * 86400
        for path in root.rglob("*"):
            if path.suffix not in (".body", ".json") or path.is_symlink() or not path.is_file():
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    counts["removed"] += 1
                elif find_leaks([path.read_text(encoding="utf-8", errors="replace")]):
                    counts["leaks"] += 1
            except OSError:
                counts["errors"] += 1
        return counts

    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        base = self.cache_dir / "http" / key[:2] / key
        return base.with_suffix(".json"), base.with_suffix(".body")

    def _cache_read(self, url: str, max_age_days: float) -> Fetched | None:
        meta_path, body_path = self._cache_paths(url)
        if not meta_path.is_file() or not body_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        age = clock.now() - dt.datetime.fromisoformat(meta["fetched_at"])
        if not isinstance(meta.get("url"), str) or meta["url"] != url or age > dt.timedelta(days=max_age_days):
            return None
        body = body_path.read_bytes()
        # тело и мета — два файла: сбой между их записью оставил бы новое тело под старой датой (записи до этой
        # проверки — без sha256)
        if "sha256" in meta and hashlib.sha256(body).hexdigest() != meta["sha256"]:
            return None
        return Fetched(url, meta["status"], body, meta["content_type"], meta["fetched_at"], True)

    def _cache_write(self, fetched: Fetched) -> None:
        meta_path, body_path = self._cache_paths(fetched.url)
        if not fetched.content:
            if fetched.from_cache:  # фильтр отверг старое тело, его нельзя оставлять даже при сбое повторного GET
                body_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
            return
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(body_path, fetched.content)
        write_atomic(meta_path, json.dumps({"url": fetched.url, "status": fetched.status,
                                            "content_type": fetched.content_type, "fetched_at": fetched.fetched_at,
                                            "sha256": hashlib.sha256(fetched.content).hexdigest()}).encode("utf-8"))
