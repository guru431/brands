"""GLEIF Level 2: прямой материнский (консолидирующий) родитель по LEI. Данные CC0, ключ не нужен."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from brands.http import FetchError, Http
from brands.norm import latin_lookalikes

API = "https://api.gleif.org/api/v1"
PERSON_REASONS = {"NATURAL_PERSONS"}  # NO_KNOWN_PERSON — контролирующего лица нет, это не «физлица»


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


def _record(item: dict) -> LeiRecord:
    attrs = item.get("attributes") or {}
    entity = attrs.get("entity") or {}
    legal = (entity.get("legalName") or {}).get("name") or ""
    others = [n.get("name") for key in ("otherNames", "transliteratedOtherNames") for n in entity.get(key) or []
              if isinstance(n, dict) and n.get("name")]
    return LeiRecord(lei=attrs.get("lei") or item.get("id") or "", name=legal,
                     country=(entity.get("legalAddress") or {}).get("country"),
                     registered_as=entity.get("registeredAs"),
                     names=tuple(dict.fromkeys(n for n in (legal, *others) if n)),
                     entity_status=entity.get("status"),
                     lei_status=(attrs.get("registration") or {}).get("status"),
                     category=entity.get("category"))


def is_person(record: LeiRecord) -> bool:
    """LEI предпринимателя: юридическое название — имя человека, в базу и на сайт его не пишут."""
    return record.category == "SOLE_PROPRIETOR"


def parse_records(data: dict) -> list[LeiRecord]:
    items = data.get("data") or []
    if isinstance(items, dict):
        items = [items]
    return [_record(i) for i in items if isinstance(i, dict)]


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
        return fetched.json()
    except ValueError as exc:
        raise FetchError(f"GLEIF: не JSON на {what}", status=200, body=fetched.content[:200]) from exc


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
        else:
            raise ValueError("нужен рег. номер или название")
        fetched = self.http.get(f"{API}/lei-records", params=params, robots=False)
        records = parse_records(_data(fetched, f"поиск записи «{reg_no or name}»"))
        return (records[0] if len(records) == 1 else None), fetched.content, fetched.url

    def search(self, name: str) -> list[LeiRecord]:
        """Кандидаты по названию: legalName (GLEIF ищет по словам) и полнотекстовый поиск, без повторов по LEI.
        Ответ не 200 — FetchError: название уходит на повтор."""
        found: dict[str, LeiRecord] = {}
        for key in ("filter[entity.legalName]", "filter[fulltext]"):
            fetched = self.http.get(f"{API}/lei-records", params={key: name, "page[size]": 50}, robots=False)
            for record in parse_records(_data(fetched, f"поиск «{name}»")):
                found.setdefault(record.lei, record)
        return list(found.values())

    def parent(self, lei: str) -> tuple[Parent, bytes, str]:
        """Родитель или причина, по которой его нет. 404 на оба запроса — у записи нет ни того, ни другого;
        любой другой не-200 — FetchError, а не «дальше не прослежено»."""
        url = f"{API}/lei-records/{lei}/direct-parent"
        fetched = self.http.get(url, robots=False)
        records = parse_records(_data(fetched, f"родителя {lei}", missing_ok=True) or {})
        if records:
            return Parent(records[0], None), fetched.content, url
        ex_url = f"{url}-reporting-exception"
        exception = self.http.get(ex_url, robots=False)
        data = _data(exception, f"исключение {lei}", missing_ok=True) or {}
        return Parent(None, ((data.get("data") or {}).get("attributes") or {}).get("reason")), exception.content, ex_url
