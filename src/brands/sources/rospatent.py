"""Открытый реестр товарных знаков Роспатента: CSV раз в месяц, CC BY 3.0, ссылка на источник обязательна."""
from __future__ import annotations

import csv
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from brands import clock, store
from brands.db import tx
from brands.http import FetchError, remove_legacy_downloads, temporary_download
from brands.persons import find_leaks, foreign_holder_is_org, is_individual, is_person_inn, mask_person_inns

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


def is_current(actual: int, expiry_date: str | None) -> bool:
    return bool(actual) and (expiry_date is None or expiry_date >= clock.today().isoformat())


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
    if not reg_no or find_leaks([reg_no]) or is_individual(reg_no):
        return None
    inn = d.get("right holder inn") or None
    company_inn = inn if inn and len(inn) == 10 and inn.isascii() and inn.isdigit() else None
    country = d.get("right holder country code", "").upper() or None
    name = d.get("right holder name") or d.get("foreign right holder name") or None
    if is_person_inn(inn) or find_leaks([inn or ""]) or is_individual(name):
        person = True
    elif country in (None, "RU"):
        person = company_inn is None
    else:
        person = not foreign_holder_is_org(name)
    url = (d.get("publication URL") or card_url(reg_no)).replace("http://", "https://", 1)
    if find_leaks([url]) or is_individual(url):
        url = card_url(reg_no)
    if country and (len(country) != 2 or not country.isascii() or not country.isalpha()):
        return None
    ogrn = d.get("right holder ogrn", "")
    ogrn = ogrn if len(ogrn) == 13 and ogrn.isdigit() else None  # опечатки в CSV бывают похожи на ИНН физлица
    return TmRow(
        reg_no=reg_no, reg_date=_date(d.get("registration date")), expiry_date=_date(d.get("expiration date")),
        holder_name=None if person or not name else mask_person_inns(name), holder_country=country,
        holder_ogrn=None if person else ogrn,
        holder_inn=None if person else company_inn,
        holder_is_person=person,
        actual=d.get("actual", "").lower() == "true", card_url=url,
    )


def iter_rows(path: Path) -> Iterator[TmRow]:
    csv.field_size_limit(max(csv.field_size_limit(), 1 << 24))
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, strict=True)
        required = {"registration number", "expiration date", "actual", "right holder name",
                    "right holder inn", "right holder country code"}
        fields = {_clean(k): k for k in reader.fieldnames or ()}
        if not required <= fields.keys():
            raise ValueError("в выпуске Роспатента отсутствуют обязательные столбцы")
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError(f"неполная строка выпуска Роспатента: {reader.line_num}")
            status = _clean(raw[fields["actual"]]).lower()
            if status not in ("true", "false"):
                raise ValueError(f"неизвестный статус знака Роспатента в строке {reader.line_num}")
            row = parse_row(raw)
            if row:
                yield row


@contextmanager
def _stage(con: sqlite3.Connection, path: Path, version: str, batch: int):
    con.execute("CREATE TEMP TABLE tm_staging AS SELECT * FROM tm_registry WHERE 0")
    con.execute("CREATE UNIQUE INDEX temp.tm_staging_reg ON tm_staging(reg_no)")
    try:
        yield _read_stage(con, path, version, batch)
    finally:
        con.execute("DROP TABLE temp.tm_staging")


def _read_stage(con: sqlite3.Connection, path: Path, version: str, batch: int) -> dict[str, int]:
    counts = {"rows": 0, "persons": 0}
    buf: list[tuple] = []

    def flush() -> None:
        with tx(con, immediate=False):
            con.executemany(_INSERT.replace("INTO tm_registry", "INTO temp.tm_staging"), buf)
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
    return counts


def _apply(con: sqlite3.Connection) -> None:
    existing = con.execute(
        "SELECT count(*) FROM tm_registry WHERE dataset_version = (SELECT max(dataset_version) FROM tm_registry)"
    ).fetchone()[0]
    incoming = con.execute("SELECT count(*) FROM temp.tm_staging").fetchone()[0]
    if not incoming or incoming * 2 < existing:
        raise ValueError(f"неполный выпуск Роспатента: {incoming} знаков при {existing} в предыдущем выпуске")
    values = "SELECT * FROM temp.tm_staging WHERE 1"
    con.execute(_INSERT.replace("VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values))
    con.execute("UPDATE tm_registry SET actual = 0 WHERE actual = 1 "
                "AND NOT EXISTS (SELECT 1 FROM temp.tm_staging WHERE tm_staging.reg_no = tm_registry.reg_no)")


def load(con: sqlite3.Connection, path: Path, version: str, *, batch: int = 5000) -> dict[str, int]:
    with _stage(con, path, version, batch) as counts, tx(con):
        _apply(con)
    return counts


def update(con: sqlite3.Connection, http, cache_dir: Path) -> dict:
    remove_legacy_downloads(cache_dir / "rospatent", "tz-*.csv*")
    passport = http.get(PASSPORT_URL)
    if passport.status != 200:
        raise FetchError(f"паспорт набора Роспатента: HTTP {passport.status}")
    url, version = latest_csv_url(passport.text())
    current = store.meta_get(con, "rospatent_version")
    if current and current >= version:
        return {"version": version, "skipped": 1}
    with temporary_download(http, url, f"tz-{version}.csv") as path:
        with _stage(con, path, version, 5000) as counts, tx(con):
            current = store.meta_get(con, "rospatent_version")
            if current and current >= version:
                return {"version": version, "skipped": 1}
            _apply(con)
            store.add_source(con, url=url, kind="registry", publisher="rospatent",
                             content=f"rospatent-tz:{version}".encode(),
                             published_at=f"{version[:4]}-{version[4:6]}-{version[6:]}")
            store.meta_set(con, "rospatent_version", version)
            store.meta_set(con, "rospatent_source_url", url)
    return {"version": version, **counts}


def scrub_holders(con: sqlite3.Connection) -> int:
    """Применить фильтр к старому зеркалу, сохраняя знак и даты и не выводя имён."""
    with tx(con):
        con.create_function("individual", 1, is_individual)
        con.create_function("masked", 1, mask_person_inns)
        try:
            people = con.execute(
                "UPDATE tm_registry SET holder_name=NULL, holder_ogrn=NULL, holder_inn=NULL, holder_is_person=1 "
                "WHERE holder_name IS NOT NULL AND individual(holder_name)").rowcount
            masked = con.execute(
                "UPDATE tm_registry SET holder_name=masked(holder_name) "
                "WHERE holder_name IS NOT NULL AND holder_name != masked(holder_name)").rowcount
            return people + masked
        finally:
            con.create_function("individual", 1, None)
            con.create_function("masked", 1, None)


def dataset_source_id(con: sqlite3.Connection) -> int:
    url = store.meta_get(con, "rospatent_source_url")
    row = None
    if url:
        row = con.execute("SELECT id FROM source WHERE url = ? ORDER BY retrieved_at DESC LIMIT 1", (url,)).fetchone()
    if row is None:
        raise RuntimeError("реестр знаков не загружен: python -m brands rospatent")
    return int(row["id"])
