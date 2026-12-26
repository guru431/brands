"""GLEIF Level 2: прямой материнский (консолидирующий) родитель по LEI. Данные CC0, ключ не нужен."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from brands.http import FetchError, Http
from brands.norm import latin_lookalikes
from brands.persons import find_leaks, is_individual

API = "https://api.gleif.org/api/v1"
PERSON_REASONS = {"NATURAL_PERSONS"}  # NO_KNOWN_PERSON — контролирующего лица нет, это не «физлица»
MAX_PAGES = 10
PAGE_SIZE = 50
VALID_LEI = ("ISSUED", "PENDING_TRANSFER", "PENDING_ARCHIVAL")


class GleifRecordError(FetchError):
    """Источник ответил, но конкретная запись не пригодна для построения цепочки."""


@dataclass(frozen=True)
class LeiRecord:
    lei: str
    name: str
    country: str | None
    registered_as: str | None
    # для поиска производителя по названию (search); в сравнении записей не участвуют
    names: tuple[str, ...] = field(default=(), compare=False)
    entity_status: str | None = field(default=None, compare=False)
    lei_status: str | None = field(default=None, compare=False)
    category: str | None = field(default=None, compare=False)  # SOLE_PROPRIETOR — человек (is_person)


@dataclass(frozen=True)
class Parent:
    record: LeiRecord | None
    exception: str | None


def _check_lei(lei):
    if not isinstance(lei, str) or not re.fullmatch("[A-Z0-9]{20}", lei):
        raise GleifRecordError("GLEIF: неверный LEI")


def _record(item: dict) -> LeiRecord:
    attrs = item.get("attributes") or {}
    entity = attrs.get("entity") or {}
    legal = (entity.get("legalName") or {}).get("name") or ""
    others = [n.get("name") for key in ("otherNames", "transliteratedOtherNames") for n in entity.get(key) or []
              if isinstance(n, dict) and n.get("name")]
    lei = attrs.get("lei") or item.get("id")
    country = (entity.get("legalAddress") or {}).get("country")
    _check_lei(lei)
    if country is not None and (not isinstance(country, str) or not re.fullmatch("[A-Z]{2}", country)):
        raise GleifRecordError("GLEIF: неверный код страны")
    return LeiRecord(lei=lei, name=legal, country=country,
                     registered_as=entity.get("registeredAs"),
                     names=tuple(dict.fromkeys(n for n in (legal, *others) if n)),
                     entity_status=entity.get("status"),
                     lei_status=(attrs.get("registration") or {}).get("status"),
                     category=entity.get("category"))


def is_person(record: LeiRecord) -> bool:
    """LEI предпринимателя: юридическое название — имя человека, в базу и на сайт его не пишут."""
    return (record.category == "SOLE_PROPRIETOR" or any(is_individual(n) for n in (record.name, *record.names))
            or bool(find_leaks([record.name, *record.names, record.registered_as or ""])))


def parse_records(data: dict) -> list[LeiRecord]:
    items = data.get("data") or []
    if isinstance(items, dict):
        items = [items]
    try:
        return [_record(i) for i in items]
    except (AttributeError, TypeError) as exc:
        raise GleifRecordError("GLEIF: неверный формат записи") from exc


# Юридические формы и служебные слова — не часть имени: «SANPELLEGRINO S.P.A» = «Sanpellegrino» с этикетки.
_FORM_ABBR = re.compile(r"\b(?:s\.?\s?p\.?\s?a|s\.?\s?a\.?\s?s|s\.?\s?a|s\.?\s?l|s\.?\s?r\.?\s?l|s\.?\s?r\.?\s?o"
                        r"|d\.?\s?o\.?\s?o|d\.?\s?d|a\.?\s?s|a\.?\s?d|b\.?\s?v|n\.?\s?v)\b\.?")
_FORM_WORDS = frozenset({"the", "and", "company", "co", "ltd", "limited", "inc", "incorporated", "corp",
                         "corporation", "gmbh", "kg", "ag", "llc", "plc", "oy", "ab", "spa", "sa", "sl", "srl", "sro",
                         "doo", "dd", "bv", "nv"})


def name_key(name: str) -> str:
    """Ключ сравнения названий: латиница без диакритики, без юридических форм и пунктуации. Нелатинское название
    («롯데칠성음료(주)») и одна только форма («Company Ltd.») дают пустой ключ — он ни с чем не совпадает."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = _FORM_ABBR.sub(" ", s)
    return " ".join(w for w in re.findall(r"[a-z0-9]+", s) if w not in _FORM_WORDS)


def _is_latin(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and all(unicodedata.name(ch, "").startswith("LATIN") for ch in letters)


def latin_name(record: LeiRecord) -> str:
    """Название для базы и сайта: юридическое, если оно латиницей, иначе первое латинское из других
    («롯데칠성음료(주)» → «LOTTE CHILSUNG BEVERAGE Co., Ltd.»); латинского нет — юридическое."""
    return next((n for n in (record.name, *record.names) if _is_latin(n)), record.name)


def _data(fetched, what: str, *, missing_ok: bool = False):
    """Разобранный ответ GLEIF. Не-200 и не-JSON (страница обслуживания с кодом 200) — FetchError: это сбой
    источника, шаг повторит запрос, а не запишет «данных нет». missing_ok — 404 значит «такой записи нет» (None)."""
    if missing_ok and fetched.status == 404:
        return None
    if fetched.status != 200:
        raise FetchError(f"GLEIF: HTTP {fetched.status} на {what}", status=fetched.status)
    try:
        data = fetched.json()
    except ValueError as exc:
        raise FetchError(f"GLEIF: не JSON на {what}", status=200) from exc
    if (not isinstance(data, dict) or data.get("errors") or "data" not in data
            or not isinstance(data["data"], (list, dict, type(None)))):
        raise FetchError(f"GLEIF: неожиданный ответ на {what}", status=200)
    return data


class Gleif:
    def __init__(self, http: Http):
        self.http = http

    def find(self, *, reg_no: str | None = None, country: str | None = None,
             name: str | None = None) -> tuple[LeiRecord | None, bytes, str]:
        if reg_no:
            params = {"filter[entity.registeredAs]": latin_lookalikes(reg_no)}
            if country:
                params["filter[entity.legalAddress.country]"] = country
        elif name:
            params = {"filter[entity.legalName]": name}
            if country:
                params["filter[entity.legalAddress.country]"] = country
        else:
            raise ValueError("нужен рег. номер или название")
        params["page[size]"] = PAGE_SIZE
        fetched = self.http.get(f"{API}/lei-records", params=params, robots=False)
        records = self._records(fetched, f"поиск записи «{reg_no or name}»")
        if reg_no:
            number = "".join(latin_lookalikes(reg_no).casefold().split())
            records = [r for r in records if r.registered_as and (not country or r.country == country)
                       and "".join(latin_lookalikes(r.registered_as).casefold().split()) == number]
        elif name:
            key = name_key(name)
            records = [r for r in records if r.entity_status == "ACTIVE" and not is_person(r)
                       and r.lei_status in VALID_LEI and (not country or r.country == country)
                       and key and key in {name_key(n) for n in r.names or (r.name,)}]
        return (records[0] if len(records) == 1 else None), fetched.content, fetched.url

    def _records(self, fetched, what: str) -> list[LeiRecord]:
        seen = {fetched.url}
        records: dict[str, LeiRecord] = {}
        while True:
            data = _data(fetched, what)
            meta = data.get("meta") or {}
            pagination = meta.get("pagination", {}) if isinstance(meta, dict) else None
            if not isinstance(pagination, dict):
                raise FetchError("GLEIF: неверная пагинация")
            for key, limit in (("lastPage", MAX_PAGES), ("total", MAX_PAGES * PAGE_SIZE)):
                value = pagination.get(key)
                if value is not None:
                    if not re.fullmatch(r"[0-9]{1,12}", str(value)):
                        raise FetchError("GLEIF: неверный размер выдачи")
                    if int(value) > limit:
                        return []  # неполная выдача не доказывает уникальность
            for record in parse_records(data):
                if not record.lei or not record.name:
                    raise GleifRecordError(f"GLEIF: неполная запись на {what}")
                records.setdefault(record.lei, record)
                if len(records) > MAX_PAGES * PAGE_SIZE:
                    return []
            links = data.get("links") or {}
            if not isinstance(links, dict):
                raise FetchError(f"GLEIF: неверный список ссылок на {what}")
            following = links.get("next")
            if following is None:
                return list(records.values())
            if not isinstance(following, str) or not following:
                raise FetchError(f"GLEIF: неверная ссылка на следующую страницу на {what}")
            if len(seen) >= MAX_PAGES:
                return []
            url = urljoin(fetched.url, following)
            target, expected = urlsplit(url), urlsplit(f"{API}/lei-records")
            if (target.scheme, target.netloc, target.path) != (expected.scheme, expected.netloc, expected.path) or url in seen:
                raise FetchError(f"GLEIF: неверная ссылка на следующую страницу на {what}")
            seen.add(url)
            fetched = self.http.get(url, robots=False)

    def search(self, name: str) -> list[LeiRecord]:
        """Кандидаты по названию: legalName (GLEIF ищет по словам) и полнотекстовый поиск, без повторов по LEI.
        Ответ не 200 — FetchError: название уходит на повтор."""
        found: dict[str, LeiRecord] = {}
        for key in ("filter[entity.legalName]", "filter[fulltext]"):
            fetched = self.http.get(f"{API}/lei-records", params={key: name, "page[size]": PAGE_SIZE}, robots=False)
            for record in self._records(fetched, f"поиск «{name}»"):
                found.setdefault(record.lei, record)
        return list(found.values())

    def parent(self, lei: str) -> tuple[Parent, bytes, str]:
        """Родитель или причина, по которой его нет. 404 на оба запроса — у записи нет ни того, ни другого;
        любой другой не-200 — FetchError, а не «дальше не прослежено»."""
        _check_lei(lei)
        url = f"{API}/lei-records/{lei}/direct-parent"
        fetched = self.http.get(url, robots=False)
        data = _data(fetched, f"родителя {lei}", missing_ok=True)
        records = parse_records(data or {})
        if records:
            if len(records) != 1 or not records[0].lei or not records[0].name:
                raise GleifRecordError(f"GLEIF: некорректная запись родителя {lei}")
            return Parent(records[0], None), fetched.content, url
        if data and data["data"] not in (None, []):
            raise GleifRecordError(f"GLEIF: некорректная запись родителя {lei}")
        ex_url = f"{url}-reporting-exception"
        exception = self.http.get(ex_url, robots=False)
        data = _data(exception, f"исключение {lei}", missing_ok=True)
        entry = data["data"] if data else None
        if entry is None or entry == []:
            return Parent(None, None), exception.content, ex_url
        attrs = entry.get("attributes") if isinstance(entry, dict) else None
        reason = attrs.get("reason") if isinstance(attrs, dict) else None
        if not isinstance(reason, str) or not reason:
            raise GleifRecordError(f"GLEIF: некорректное исключение {lei}")
        return Parent(None, reason), exception.content, ex_url
