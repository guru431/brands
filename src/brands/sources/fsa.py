"""Открытый реестр деклараций о соответствии Росаккредитации: выпуски 7z, в архиве — CSV по месяцу регистрации.
В выпусках есть ИП и физлица с ФИО: такая сторона декларации отбрасывается при чтении, архив после загрузки удаляется."""
from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from brands.persons import is_individual, is_person_inn, mask_person_inns

PASSPORT_URL = "https://fsa.gov.ru/opendata/7736638268-rds/"
PUBLISHER = "fsa.gov.ru"
TEXT_LIMIT = 400  # знаков полного наименования: дальше марку бренда проба не искала
_ARCHIVE_RE = re.compile(r"data-\d{8}-structure-\d{8}\.7z")
_PERIOD_RE = re.compile(r"(\d{8})[-_](\d{8})\.csv$", re.IGNORECASE)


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


def archive_names(passport_html: str) -> list[str]:
    return sorted(set(_ARCHIVE_RE.findall(passport_html)))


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


def members(path: Path) -> list[Member]:
    """CSV-файлы архива по `7z l -slt`; файлы без периода в имени (описание структуры) не берутся."""
    out = subprocess.run(["7z", "l", "-slt", str(path)], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", check=True).stdout
    found = []
    for block in out.split("----------", 1)[-1].split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.strip().splitlines() if " = " in line)
        name = fields.get("Path", "")
        if _PERIOD_RE.search(name) and "D" not in fields.get("Attributes", "").split(" ")[0]:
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
    proc = subprocess.Popen(["7z", "x", "-so", "-bd", str(path), member], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    try:
        yield io.TextIOWrapper(io.BufferedReader(_Checked(proc, member)), encoding="utf-8-sig", errors="replace",
                               newline="")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()


def _clean(value) -> str:
    return value.replace("﻿", "").strip() if isinstance(value, str) else ""


def _side(kind, name, inn) -> tuple[str | None, str | None]:
    """(название, ИНН) заявителя или изготовителя; физлицо — (None, None) целиком, ИНН не из 10 цифр — None."""
    kind, name, inn = _clean(kind).lower(), _clean(name), _clean(inn)
    if not name or is_person_inn(inn) or "индивидуальн" in kind or "физическ" in kind or is_individual(name):
        return None, None
    return name, inn if len(inn) == 10 and inn.isdigit() else None


def _reg_date(value) -> str | None:
    v = _clean(value)
    if re.match(r"\d{4}-\d{2}-\d{2}", v):
        return v[:10]
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", v)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def parse_rows(fh: TextIO) -> Iterator[Decl]:
    """Декларации CSV выпуска без недействительных и без физлиц. Текст — торговая марка и начало полного наименования,
    12-значные числа в нём замаскированы; текст, где упомянут ИП, не берётся вместе с декларацией (в нём ФИО)."""
    csv.field_size_limit(max(csv.field_size_limit(), 1 << 24))  # бывает наименование в сотни тысяч знаков
    for raw in csv.DictReader(fh, delimiter=";"):
        if "недействител" in _clean(raw.get("Статус")).lower():
            continue
        maker = _side(raw.get("Тип изготовителя"), raw.get("Изготовитель"), raw.get("ИНН производителя"))
        applicant = _side(raw.get("Тип заявителя"), raw.get("Заявитель"), raw.get("ИНН Заявителя"))
        text = f"{_clean(raw.get('Торговая марка'))} ; {_clean(raw.get('Полное наименование'))[:TEXT_LIMIT]}"
        if maker[0] is None and applicant[0] is None or is_individual(text):
            continue
        yield Decl(number=_clean(raw.get("Номер ДС")), reg_date=_reg_date(raw.get("Дата рег")),
                   text=mask_person_inns(text), maker_inn=maker[1], maker_name=maker[0],
                   applicant_inn=applicant[1], applicant_name=applicant[0])
