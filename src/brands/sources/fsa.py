"""Открытый реестр деклараций о соответствии Росаккредитации: выпуски 7z, в архиве — CSV по месяцу регистрации.
В выпусках есть ИП и физлица с ФИО: такая сторона декларации отбрасывается при чтении, архив после загрузки удаляется."""
from __future__ import annotations

import csv
import io
import itertools
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from brands import clock
from brands.db import tx
from brands.fsutil import parser_env
from brands.persons import foreign_holder_is_org, is_individual, is_person_inn, mask_person_inns

PASSPORT_URL = "https://fsa.gov.ru/opendata/7736638268-rds/"
# Поля CSV, которые читает parse_rows (structure-20241001.csv, сверено 2026-10-21).
FIELDS = ("Номер ДС", "Дата рег", "Статус", "Тип заявителя", "Заявитель", "ИНН Заявителя", "Тип изготовителя",
          "Изготовитель", "ИНН производителя", "Торговая марка", "Полное наименование")
CODES = "Коды ОКПД2 / ТНВЭД"  # товарная область декларации; поля нет — область неизвестна, шаг не падает
CODE_RE = re.compile(r"[0-9]{2,10}|[0-9]{2}(?:\.[0-9]+)+")
# Старый формат (structure-20190917.csv) — апрель — октябрь 2022 года в архиве за 2022 год (проверено 2026-10-21):
# поля по-английски, торговой марки нет (марка — в наименовании и сведениях о продукции); вид лица заявителя — в
# person_applicant_type, а applicant_type — его роль («Изготовитель», «Поставщик»).
OLD_FIELDS = ("id_decl", "reg_number", "decl_status", "decl_type", "date_beginning", "date_finish", "declaration_scheme",
              "product_object_type_decl", "product_type", "product_group", "product_name", "asproduct_info",
              "product_tech_reg", "organ_to_certification_name", "organ_to_certification_reg_number", "basis_for_decl",
              "old_basis_for_decl", "applicant_type", "person_applicant_type", "applicant_ogrn", "applicant_inn",
              "applicant_name", "manufacturer_type", "manufacturer_ogrn", "manufacturer_inn", "manufacturer_name")
_FROM_OLD = {"Номер ДС": "reg_number", "Дата рег": "date_beginning", "Статус": "decl_status",
             "Тип заявителя": "person_applicant_type", "Заявитель": "applicant_name", "ИНН Заявителя": "applicant_inn",
             "Тип изготовителя": "manufacturer_type", "Изготовитель": "manufacturer_name",
             "ИНН производителя": "manufacturer_inn"}
_OLD_PRODUCT = ("product_name", "asproduct_info")
PUBLISHER = "fsa.gov.ru"
TEXT_LIMIT = 400  # знаков полного наименования: дальше марку бренда проба не искала
_ARCHIVE_RE = re.compile(r"data-(\d{8})-structure-(\d{8})\.7z")
_PERIOD_RE = re.compile(r"(\d{8})[-_](\d{8})\.csv$", re.IGNORECASE)
_BATCH = 10000

# Зеркало — отдельная база рядом с основной: выдержка из выпусков без физлиц, пересобирается из них же. Названия юрлиц —
# в decl_org: в 5,1 млн деклараций с юрлицами они почти сплошь повторы (замер 2026-10-21: зеркало ≈ 1,4 ГБ). У
# зарубежного юрлица inn = '' — с NULL уникальность (inn, name) не работала бы. decl_file — какой файл дал строки
# периода: один месяц лежит в нескольких выпусках, грузится самый новый; выпуск строки — по её периоду отсюда. Номеров
# источников основной базы в зеркале нет: его переносят между базами (репетиция на копии), источник выпуска ищется по
# имени. Индекса по периоду нет (161 МБ): он нужен только при замене уже загруженного периода — это проход по таблице.
MIRROR_SCHEMA = """
CREATE TABLE IF NOT EXISTS decl_archive (name TEXT PRIMARY KEY, loaded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decl_file (period TEXT PRIMARY KEY, archive TEXT NOT NULL, member TEXT NOT NULL,
                                      modified TEXT NOT NULL, rows INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS decl_org (id INTEGER PRIMARY KEY, inn TEXT NOT NULL DEFAULT '', name TEXT NOT NULL,
                                     UNIQUE (inn, name));
CREATE TABLE IF NOT EXISTS decl (period TEXT NOT NULL, number TEXT NOT NULL, reg_date TEXT, text TEXT NOT NULL,
                                 maker_id INTEGER REFERENCES decl_org(id), applicant_id INTEGER REFERENCES decl_org(id),
                                 codes TEXT);
CREATE TABLE IF NOT EXISTS decl_revoked (period TEXT NOT NULL, number TEXT NOT NULL,
                                         PRIMARY KEY (period, number));
"""
# Зеркало до 2026-10-22: имя выпуска в каждой строке decl (≈ 0,2 ГБ), номер источника в decl_archive, индекс по периоду.
_LEGACY = (("decl", "archive"), ("decl_archive", "source_id"))


class FormatError(ValueError):
    """Формат выпуска сменился (нет нужных полей, ни одной декларации с юрлицом): шаг падает — проблема уходит в
    problems.json, а не грузит месяц пустым и не помечает выпуск загруженным."""


@dataclass(frozen=True)
class Member:
    """CSV в архиве выпуска: period — месяц регистрации («20260801-20260831»), modified — время файла по 7z."""
    name: str
    period: str
    modified: str


@dataclass(frozen=True)
class Decl:
    """Декларация без физлиц: *_inn — только 10 цифр; у зарубежного юрлица ИНН нет, а название есть."""
    number: str
    reg_date: str | None
    text: str
    maker_inn: str | None
    maker_name: str | None
    applicant_inn: str | None
    applicant_name: str | None
    codes: str | None = None  # коды ТН ВЭД / ОКПД2 через «;» (до пяти); в старом формате их нет
    revoked: bool = False


def archive_names(passport_html: str) -> list[str]:
    return sorted({m.group(0) for m in _ARCHIVE_RE.finditer(passport_html)})


def superseded(name: str, loaded: set[str]) -> bool:
    """Данные выпуска уже загружены из другого: дата данных та же, структура не старше. Сервер обрывает
    data-20221231-structure-20250604.7z на ~1 ГБ, а те же месяцы лежат в …-structure-20250701 — без этой проверки
    обрыв повторялся бы каждый месяц."""
    data, structure = _ARCHIVE_RE.fullmatch(name).groups()
    return any((m := _ARCHIVE_RE.fullmatch(other)) and m.group(1) == data and m.group(2) >= structure
               for other in loaded - {name})


def archive_date(name: str) -> str:
    """Дата выпуска — первая дата в имени: data-20260831-… → 2026-08-31."""
    d = name.removeprefix("data-")[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def period_of(member: str) -> str:
    m = _PERIOD_RE.search(member)
    if m is None:
        raise ValueError(f"в имени файла нет периода: {member}")
    return f"{m.group(1)}-{m.group(2)}"


def require_7z() -> None:
    if shutil.which("7z") is None:
        raise RuntimeError("нет 7z: apt install p7zip-full")


def _validate_member(name: str):
    if ".." in name or not re.fullmatch(r"\w[\w .()-]*(?:/\w[\w .()-]*)*", name):
        raise FormatError("небезопасное имя файла в архиве")


def members(path: Path) -> list[Member]:
    """CSV-файлы архива по `7z l -slt`; файлы без периода в имени (описание структуры) не берутся."""
    out = subprocess.run(["7z", "l", "-slt", "--", str(path)], env=parser_env(), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", check=True).stdout
    found = []
    for block in out.split("----------", 1)[-1].split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.strip().splitlines() if " = " in line)
        name = fields.get("Path", "")
        if _PERIOD_RE.search(name) and "D" not in fields.get("Attributes", "").split(" ")[0]:
            _validate_member(name)
            found.append(Member(name, period_of(name), fields.get("Modified", "")))
    return found


class _Checked(io.RawIOBase):
    """Поток распаковки: конец потока с ненулевым кодом 7z — ошибка, а не тихо оборванный файл (иначе период
    заменился бы частью строк)."""

    def __init__(self, proc: subprocess.Popen, member: str):
        self._proc, self._member = proc, member

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        n = self._proc.stdout.readinto(buffer)
        if not n and self._proc.wait() != 0:
            raise RuntimeError(f"7z: {self._member} не распакован (код {self._proc.returncode})")
        return n


@contextmanager
def open_member(path: Path, member: str) -> Iterator[TextIO]:
    """Файл архива потоком из `7z x -so` — на диск не распаковывается."""
    _validate_member(member)
    proc = subprocess.Popen(["7z", "x", "-so", "-bd", "--", str(path), member], env=parser_env(),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    try:
        with io.TextIOWrapper(io.BufferedReader(_Checked(proc, member)), encoding="utf-8-sig", errors="replace",
                              newline="") as stream:
            yield stream
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()


def _clean(value) -> str:
    """Значение поля без BOM и пробелов; литерал null (старый формат) — пусто."""
    value = value.replace("﻿", "").strip() if isinstance(value, str) else ""
    return "" if value == "null" else value


def _side(kind, name, inn) -> tuple[str | None, str | None]:
    """(название, ИНН) заявителя или изготовителя; физлицо — (None, None) целиком, ИНН не из 10 цифр — None. Сторона
    без ИНН и без типа «юридическое лицо» берётся, только если в названии есть форма юрлица: иначе это может быть имя
    человека (как у правообладателей Роспатента)."""
    kind, name, inn = _clean(kind).lower(), _clean(name), _clean(inn)
    if not name or is_person_inn(inn) or "индивидуальн" in kind or "физическ" in kind or is_individual(name):
        return None, None
    inn = inn if len(inn) == 10 and inn.isascii() and inn.isdigit() else None
    if inn is None and "юридическ" not in kind and not foreign_holder_is_org(name):
        return None, None
    return mask_person_inns(name), inn  # казахстанский БИН в названии — 12 цифр, как ИИН человека


def _reg_date(value) -> str | None:
    v = _clean(value)
    if re.match(r"\d{4}-\d{2}-\d{2}", v):
        return v[:10]
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", v)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def _require(needed, fieldnames) -> None:
    missing = [f for f in needed if f not in (fieldnames or ())]
    if missing:
        raise FormatError(f"в CSV выпуска нет полей: {', '.join(missing)}")


class CsvRecordError(FormatError):
    """Запись выпуска не соответствует его шапке."""


def _checked_rows(reader: csv.DictReader) -> Iterator[dict]:
    try:
        for raw in reader:
            if None in raw or None in raw.values():
                raise CsvRecordError(f"некорректное число полей CSV в строке {reader.line_num}")
            yield raw
    except csv.Error as exc:
        raise CsvRecordError(f"некорректная запись CSV в строке {reader.line_num}") from exc


def _records(fh: TextIO) -> Iterator[dict]:
    """Строки CSV полями текущего формата (FIELDS) из любого из трёх форматов выпусков: текущего (шапка по-русски,
    «;») и старого (OLD_FIELDS) — с шапкой через «|» или без шапки через запятую. Иное — FormatError."""
    first = fh.readline()
    if not first.strip():
        return
    lines = itertools.chain([first], fh)
    if "Номер ДС" in first:
        reader = csv.DictReader(lines, delimiter=";", strict=True)
        _require(FIELDS, reader.fieldnames)
        yield from _checked_rows(reader)
        return
    if "reg_number" in first:
        reader = csv.DictReader(lines, delimiter="|" if first.count("|") > first.count(",") else ",", strict=True)
        _require((*_FROM_OLD.values(), *_OLD_PRODUCT), reader.fieldnames)
    elif len(next(csv.reader([first]))) == len(OLD_FIELDS):
        reader = csv.DictReader(lines, fieldnames=OLD_FIELDS, strict=True)
    else:
        raise FormatError(f"шапки нет, а полей в строке не {len(OLD_FIELDS)}, как в structure-20190917.csv")
    for raw in _checked_rows(reader):
        row = {new: raw.get(old) for new, old in _FROM_OLD.items()}
        product = " ".join(v for v in (_clean(raw.get(f)) for f in _OLD_PRODUCT) if v)
        yield row | {"Торговая марка": "", "Полное наименование": product}


def parse_rows(fh: TextIO, *, include_revoked: bool = False) -> Iterator[Decl]:
    """Декларации CSV выпуска без недействительных и без физлиц. Текст — торговая марка и начало полного наименования,
    12-значные числа в нём замаскированы; текст, где упомянут ИП, не берётся вместе с декларацией (в нём ФИО)."""
    csv.field_size_limit(max(csv.field_size_limit(), 1 << 24))  # бывает наименование в сотни тысяч знаков
    for raw in _records(fh):
        number = mask_person_inns(_clean(raw.get("Номер ДС")))
        if "<ИНН>" in number or is_individual(number):
            continue
        if "недействител" in _clean(raw.get("Статус")).lower():
            if include_revoked and number:
                yield Decl(number, None, "", None, None, None, None, revoked=True)
            continue
        maker = _side(raw.get("Тип изготовителя"), raw.get("Изготовитель"), raw.get("ИНН производителя"))
        applicant = _side(raw.get("Тип заявителя"), raw.get("Заявитель"), raw.get("ИНН Заявителя"))
        text = f"{_clean(raw.get('Торговая марка'))} ; {_clean(raw.get('Полное наименование'))[:TEXT_LIMIT]}"
        if maker[0] is None and applicant[0] is None or is_individual(text):
            continue
        yield Decl(number=number, reg_date=_reg_date(raw.get("Дата рег")),
                   text=mask_person_inns(text), maker_inn=maker[1], maker_name=maker[0],
                   applicant_inn=applicant[1], applicant_name=applicant[0], codes=_codes(raw.get(CODES)))


def _codes(value) -> str | None:
    """Коды ТН ВЭД (цифры, пробелы внутри убираются) или ОКПД2 (с точками) — до пяти, через «;»; иного нет — None."""
    found = []
    for part in re.split(r"[;,]", _clean(value)):
        code = re.sub(r"\s+", "", part)
        if CODE_RE.fullmatch(code):
            found.append(code)
    return ";".join(found[:5]) or None


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    dcon = sqlite3.connect(path, timeout=60, isolation_level=None)
    dcon.row_factory = sqlite3.Row
    dcon.execute("PRAGMA journal_mode = WAL")
    dcon.execute("PRAGMA synchronous = NORMAL")  # зеркало пересобирается из выпусков: потерю последней записи переживёт
    dcon.executescript(MIRROR_SCHEMA)
    legacy = [(t, c) for t, c in _LEGACY if c in {r[1] for r in dcon.execute(f"PRAGMA table_info({t})")}]
    if legacy:  # один раз: столбцы прочь, место — VACUUM (на боевом зеркале минуты, временно ещё столько же диска)
        dcon.execute("DROP INDEX IF EXISTS decl_period")
        for table, column in legacy:
            dcon.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        dcon.execute("VACUUM")
        dcon.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return dcon


def loaded_archives(dcon: sqlite3.Connection) -> set[str]:
    return {r[0] for r in dcon.execute("SELECT name FROM decl_archive")}


def add_archive(dcon: sqlite3.Connection, name: str) -> None:
    with tx(dcon):
        dcon.execute("INSERT OR REPLACE INTO decl_archive(name, loaded_at) VALUES (?, ?)", (name, clock.now_iso()))


def load_member(dcon: sqlite3.Connection, archive: str, member: Member, rows: Iterable[Decl]) -> int:
    """Строки периода из файла архива — одной транзакцией вместо прежних; 0 — период уже загружен из файла не старше
    этого (тот же месяц в другом выпуске)."""
    have = dcon.execute("SELECT modified FROM decl_file WHERE period = ?", (member.period,)).fetchone()
    if have is not None and have["modified"] >= member.modified:
        return 0
    orgs: dict[tuple[str, str], int] = {}

    def org_id(inn: str | None, name: str | None) -> int | None:
        if name is None:
            return None
        key = (inn or "", name)
        if key not in orgs:
            dcon.execute("INSERT OR IGNORE INTO decl_org(inn, name) VALUES (?, ?)", key)
            orgs[key] = dcon.execute("SELECT id FROM decl_org WHERE inn = ? AND name = ?", key).fetchone()[0]
        return orgs[key]

    count, batch, revoked = 0, [], set()
    insert = ("INSERT INTO decl(period, number, reg_date, text, maker_id, applicant_id, codes) "
              "VALUES (?, ?, ?, ?, ?, ?, ?)")
    with tx(dcon):
        if have is not None:  # строки периода и его decl_file пишутся одной транзакцией: нет файла — нет и строк
            dcon.execute("DELETE FROM decl WHERE period = ?", (member.period,))
            dcon.execute("DELETE FROM decl_revoked WHERE period = ?", (member.period,))
        for d in rows:
            if d.revoked:
                revoked.add(d.number)
                continue
            batch.append((member.period, d.number, d.reg_date, d.text, org_id(d.maker_inn, d.maker_name),
                          org_id(d.applicant_inn, d.applicant_name), d.codes))
            if len(batch) >= _BATCH:
                dcon.executemany(insert, batch)
                count, batch = count + len(batch), []
        dcon.executemany(insert, batch)
        count += len(batch)
        if not count and not revoked:  # месяц без единой декларации с юрлицом — сменился формат
            raise FormatError(f"{archive}/{member.name}: ни одной декларации с юрлицом")
        dcon.executemany("INSERT INTO decl_revoked VALUES (?, ?)", [(member.period, n) for n in sorted(revoked)])
        dcon.execute("INSERT OR REPLACE INTO decl_file(period, archive, member, modified, rows) VALUES (?, ?, ?, ?, ?)",
                     (member.period, archive, member.name, member.modified, count))
    return count
