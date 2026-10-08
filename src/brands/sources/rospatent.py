"""Открытый реестр товарных знаков Роспатента: CSV раз в месяц, CC BY 3.0, ссылка на источник обязательна."""
from __future__ import annotations

import csv
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from brands import store
from brands.db import tx
from brands.http import FetchError
from brands.persons import foreign_holder_is_org, is_person_inn

PASSPORT_URL = "https://rospatent.gov.ru/opendata/7730176088-tz"
CARD_URL = "https://www1.fips.ru/fips_servl/fips_servlet?DB=RUTM&DocNumber={}"
_CSV_RE = re.compile(r"https?://[^\"'\s<>]+/data-(\d{8})-structure-\d{8}\.csv")
_INSERT = (
    "INSERT INTO tm_registry(reg_no, reg_date, expiry_date, holder_name, holder_country, holder_ogrn, holder_inn, "
    "holder_is_person, actual, card_url, dataset_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(reg_no) DO UPDATE SET reg_date = excluded.reg_date, expiry_date = excluded.expiry_date, "
    "holder_name = excluded.holder_name, holder_country = excluded.holder_country, "
    "holder_ogrn = excluded.holder_ogrn, holder_inn = excluded.holder_inn, "
    "holder_is_person = excluded.holder_is_person, actual = excluded.actual, card_url = excluded.card_url, "
    "dataset_version = excluded.dataset_version"
)


@dataclass(frozen=True)
class TmRow:
    reg_no: str
    reg_date: str | None
    expiry_date: str | None
    holder_name: str | None
    holder_country: str | None
    holder_ogrn: str | None
    holder_inn: str | None
    holder_is_person: bool
    actual: bool
    card_url: str


def card_url(reg_no: str) -> str:
    return CARD_URL.format(reg_no)


def latest_csv_url(passport_html: str) -> tuple[str, str]:
    found = {m.group(1): m.group(0) for m in _CSV_RE.finditer(passport_html)}
    if not found:
        raise ValueError("в паспорте набора нет ссылок на CSV")
    version = max(found)
    return found[version], version


def _clean(value) -> str:
    return value.replace("﻿", "").strip() if isinstance(value, str) else ""


def _date(value) -> str | None:
    v = _clean(value)
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if len(v) == 8 and v.isdigit() else None


def parse_row(raw: dict) -> TmRow | None:
    d = {_clean(k): _clean(v) for k, v in raw.items() if k is not None}
    reg_no = d.get("registration number", "")
    if not reg_no:
        return None
    inn = d.get("right holder inn") or None
    country = d.get("right holder country code") or None
    name = d.get("right holder name") or d.get("foreign right holder name") or None
    if is_person_inn(inn):
        person = True
    elif country in (None, "RU"):
        person = not (inn and len(inn) == 10 and inn.isdigit())
    else:
        person = not foreign_holder_is_org(name)
    url = (d.get("publication URL") or card_url(reg_no)).replace("http://", "https://", 1)
    ogrn = d.get("right holder ogrn", "")
    ogrn = ogrn if len(ogrn) == 13 and ogrn.isdigit() else None  # опечатки в CSV бывают похожи на ИНН физлица
    return TmRow(
        reg_no=reg_no, reg_date=_date(d.get("registration date")), expiry_date=_date(d.get("expiration date")),
        holder_name=None if person else name, holder_country=country,
        holder_ogrn=None if person else ogrn,
        holder_inn=None if person else inn, holder_is_person=person,
        actual=d.get("actual", "").lower() == "true", card_url=url,
    )


def iter_rows(path: Path) -> Iterator[TmRow]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for raw in csv.DictReader(fh):
            row = parse_row(raw)
            if row:
                yield row


def load(con: sqlite3.Connection, path: Path, version: str, *, batch: int = 5000) -> dict[str, int]:
    counts = {"rows": 0, "persons": 0}
    buf: list[tuple] = []

    def flush() -> None:
        with tx(con):
            con.executemany(_INSERT, buf)
        buf.clear()

    for r in iter_rows(path):
        counts["rows"] += 1
        counts["persons"] += int(r.holder_is_person)
        buf.append((r.reg_no, r.reg_date, r.expiry_date, r.holder_name, r.holder_country, r.holder_ogrn,
                    r.holder_inn, int(r.holder_is_person), int(r.actual), r.card_url, version))
        if len(buf) >= batch:
            flush()
    if buf:
        flush()
    with tx(con):
        con.execute("UPDATE tm_registry SET actual = 0 WHERE dataset_version != ?", (version,))
    return counts


def update(con: sqlite3.Connection, http, cache_dir: Path) -> dict:
    passport = http.get(PASSPORT_URL)
    if passport.status != 200:
        raise FetchError(f"паспорт набора Роспатента: HTTP {passport.status}")
    url, version = latest_csv_url(passport.text())
    if store.meta_get(con, "rospatent_version") == version:
        return {"version": version, "skipped": 1}
    path = http.download(url, cache_dir / "rospatent" / f"tz-{version}.csv")
    try:
        counts = load(con, path, version)
    finally:
        path.unlink(missing_ok=True)  # 690 МБ хранить незачем
    with tx(con):
        store.add_source(con, url=url, kind="registry", publisher="rospatent",
                         content=f"rospatent-tz:{version}".encode(),
                         published_at=f"{version[:4]}-{version[4:6]}-{version[6:]}")
        store.meta_set(con, "rospatent_version", version)
        store.meta_set(con, "rospatent_source_url", url)
    return {"version": version, **counts}


def dataset_source_id(con: sqlite3.Connection) -> int:
    url = store.meta_get(con, "rospatent_source_url")
    row = None
    if url:
        row = con.execute("SELECT id FROM source WHERE url = ? ORDER BY retrieved_at DESC LIMIT 1", (url,)).fetchone()
    if row is None:
        raise RuntimeError("реестр знаков не загружен: python -m brands rospatent")
    return int(row["id"])
