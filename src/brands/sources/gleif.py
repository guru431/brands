"""GLEIF Level 2: прямой материнский (консолидирующий) родитель по LEI. Данные CC0, ключ не нужен."""
from __future__ import annotations

from dataclasses import dataclass

from brands.http import Http

API = "https://api.gleif.org/api/v1"
PERSON_REASONS = {"NATURAL_PERSONS"}  # NO_KNOWN_PERSON — контролирующего лица нет, это не «физлица»


@dataclass(frozen=True)
class LeiRecord:
    lei: str
    name: str
    country: str | None
    registered_as: str | None


@dataclass(frozen=True)
class Parent:
    record: LeiRecord | None
    exception: str | None


# ЕГРЮЛ пишет иностранные рег. номера кириллицей, похожей на латиницу («СНЕ-106.839.680», «НЕ 333642»).
_LOOKALIKES = str.maketrans("АВЕКМНОРСТХУавекмнорстху", "ABEKMHOPCTXYabekmhopctxy")


def latin_lookalikes(text: str) -> str:
    return text.translate(_LOOKALIKES)


def _record(item: dict) -> LeiRecord:
    attrs = item.get("attributes") or {}
    entity = attrs.get("entity") or {}
    return LeiRecord(lei=attrs.get("lei") or item.get("id") or "",
                     name=(entity.get("legalName") or {}).get("name") or "",
                     country=(entity.get("legalAddress") or {}).get("country"),
                     registered_as=entity.get("registeredAs"))


def parse_records(data: dict) -> list[LeiRecord]:
    items = data.get("data") or []
    if isinstance(items, dict):
        items = [items]
    return [_record(i) for i in items if isinstance(i, dict)]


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
        records = parse_records(fetched.json()) if fetched.status == 200 else []
        return (records[0] if len(records) == 1 else None), fetched.content, fetched.url

    def parent(self, lei: str) -> tuple[Parent, bytes, str]:
        url = f"{API}/lei-records/{lei}/direct-parent"
        fetched = self.http.get(url, robots=False)
        if fetched.status == 200:
            records = parse_records(fetched.json())
            if records:
                return Parent(records[0], None), fetched.content, url
        ex_url = f"{url}-reporting-exception"
        exception = self.http.get(ex_url, robots=False)
        if exception.status == 200:
            reason = ((exception.json().get("data") or {}).get("attributes") or {}).get("reason")
            return Parent(None, reason), exception.content, ex_url
        return Parent(None, None), exception.content, ex_url
