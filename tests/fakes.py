"""Подделки внешних клиентов для тестов. Ответы — синтетические, по документированным схемам."""
from __future__ import annotations

import httpx

from brands.http import Http


def mock_http(tmp_path, routes: dict[str, tuple[int, bytes, str]]) -> Http:
    """Http поверх MockTransport: маршрут — самый длинный совпавший префикс URL, robots.txt → 404."""
    ordered = sorted(routes.items(), key=lambda kv: len(kv[0]), reverse=True)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        url = str(request.url)
        for prefix, (status, body, ctype) in ordered:
            if url.startswith(prefix):
                return httpx.Response(status, content=body, headers={"content-type": ctype})
        return httpx.Response(404)

    return Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)


class FakeLlm:
    """Подменяет brands.llm.Llm: ответ выбирается по системному промпту.

    claims и holders — список или функция(user) -> список.
    """

    def __init__(self, *, claims=None, holders=None):
        self.claims = claims
        self.holders = holders
        self.calls: list[tuple[str, str]] = []

    def ask_json(self, *, system: str, user: str) -> dict:
        from brands import llm

        self.calls.append((system, user))
        if system == llm.EXTRACT_SYSTEM:
            return {"claims": self.claims(user) if callable(self.claims) else list(self.claims or [])}
        if system == llm.SHAREHOLDERS_SYSTEM:
            return {"holders": self.holders(user) if callable(self.holders) else list(self.holders or [])}
        raise AssertionError("неизвестный системный промпт")


class FakeEgrul:
    """Подменяет Egrul: companies — {ИНН: текст выписки}, searches — {запрос: строки /search-result}.

    limit_after — после стольких вызовов бросать EgrulLimit (как при капче или лимите за запуск).
    limit и used — как у Egrul: лимит запросов за запуск и сколько уже потрачено (каждый вызов — запрос).
    """

    def __init__(self, companies=None, searches=None, limit_after=None, limit=None):
        self.companies = companies or {}
        self.searches = searches or {}
        self.limit_after = limit_after
        self.limit = float("inf") if limit is None else limit
        self.calls: list[tuple[str, str]] = []

    @property
    def used(self):
        return len(self.calls)

    def _tick(self, call):
        from brands.sources.egrul import EgrulLimit

        if self.limit_after is not None and len(self.calls) >= self.limit_after:
            raise EgrulLimit("egrul.nalog.ru просит капчу")
        self.calls.append(call)

    def company(self, inn):
        from brands.sources import egrul

        self._tick(("company", inn))
        if inn not in self.companies:
            raise egrul.EgrulError(f"ИНН {inn} не найден в ЕГРЮЛ")
        card = egrul.parse_extract(self.companies[inn], inn)
        return card, egrul.card_bytes(card)

    def search(self, query, *, region=""):
        from brands.sources import egrul

        self._tick(("search", query))
        rows = self.searches.get(query, [])
        return egrul.parse_search(rows), egrul.search_bytes(rows)

    def search_exact(self, query):
        from brands.sources import egrul

        self._tick(("exact", query))
        rows = self.searches.get(query, [])
        return egrul.parse_search(rows) if egrul.fits_page(rows) else None


class FakeGleif:
    """records: {(reg_no, country) или ("name", name): LeiRecord}; parents: {lei: Parent};
    searches: {название: [LeiRecord]} для search; fail_search — search бросает FetchError (сбой сети)."""

    def __init__(self, records=None, parents=None, searches=None, fail_search=False):
        self.records = records or {}
        self.parents = parents or {}
        self.searches = searches or {}
        self.fail_search = fail_search
        self.searched: list[str] = []

    def find(self, *, reg_no=None, country=None, name=None):
        from brands.sources.gleif import API

        key = (reg_no, country) if reg_no else ("name", name)
        return self.records.get(key), b"{}", f"{API}/lei-records?find={key}"

    def parent(self, lei):
        from brands.sources.gleif import API, Parent

        return self.parents.get(lei, Parent(None, None)), b"{}", f"{API}/lei-records/{lei}/direct-parent"

    def search(self, name):
        from brands.http import FetchError

        self.searched.append(name)
        if self.fail_search:
            raise FetchError("GLEIF: HTTP 503")
        return list(self.searches.get(name, []))


class FakeGirbo:
    """Подменяет sources.girbo.Girbo: orgs — {ИНН: номер организации}, reports — {номер: Report},
    pdfs — {адрес: байты}; fail — ИНН, на которых поиск бросает GirboError (сбой источника)."""

    def __init__(self, orgs=None, reports=None, pdfs=None, fail=()):
        self.orgs = orgs or {}
        self.reports = reports or {}
        self.pdfs = pdfs or {}
        self.fail = set(fail)
        self.downloads: list[str] = []

    def org_id(self, inn):
        from brands.sources.girbo import GirboError

        if inn in self.fail:
            raise GirboError(f"поиск ГИР БО по ИНН {inn}: HTTP 500")
        return self.orgs.get(inn)

    def latest_report(self, org_id):
        return self.reports.get(org_id)

    def download(self, url):
        from brands.sources.girbo import GirboError

        self.downloads.append(url)
        if url not in self.pdfs:
            raise GirboError(f"{url}: HTTP 404")
        return self.pdfs[url]
