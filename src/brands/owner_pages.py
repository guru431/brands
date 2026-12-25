"""Страницы о владельцах юрлиц (config/owner-pages.toml): адреса подобраны вручную — конвейер поисковиками не пользуется."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from brands.pagetext import PageTextError, page_range

KINDS = ("company_report", "press")
# nm: и lei: — зарубежные юрлица без рег. номера (store.foreign_org_id): их создают gaps и GLEIF
_ORG = re.compile(r"^(ru:\d{10}|(xx|nm):[A-Z]{2}:\S+|lei:[A-Z0-9]{20})$")
_KEYS = {"org", "url", "kind", "pdf_pages", "note", "own_site", "text_from", "subsidiary_of", "report_year"}
_COUNTRY = re.compile(r"^[A-Z]{2}$")


class OwnerPagesError(ValueError):
    pass


@dataclass(frozen=True)
class OwnerPage:
    org: str        # id юрлица в базе: ru:<ИНН>, xx:<страна>:<рег. номер>, nm:<страна>:<ключ>, lei:<LEI>
    url: str
    kind: str       # company_report — сайт самой компании или её группы; press — остальное
    pdf_pages: str | None
    note: str
    # страница на собственном сайте этого юрлица: «Компания входит в группу …» называет его самим сайтом,
    # цитата не обязана содержать название (решение владельца 2026-10-10)
    own_site: bool = False
    # место в длинном документе (годовой отчёт): текст берётся с первой строки, где есть эта строка
    text_from: str | None = None
    # (название группы, страна): страница — список дочерних компаний из годового отчёта этой группы. Владельца строка
    # списка не называет — им записывается группа; такое звено — контроль и при доле не больше половины
    # (resolve.consolidated; решение владельца 2026-10-13)
    subsidiary_of: tuple[str, str] | None = None
    report_year: int | None = None


def parse(data: dict) -> list[OwnerPage]:
    unknown = sorted(set(data) - {"page"})
    if unknown:  # опечатка [[pages]] иначе молча дала бы 0 страниц
        raise OwnerPagesError(f"owner-pages: неизвестные ключи верхнего уровня {unknown} — записи задаются [[page]]")
    items = data.get("page", [])
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise OwnerPagesError("owner-pages: page — нужен массив таблиц [[page]] (двойные скобки), а не [page]")
    pages, seen = [], set()
    for n, item in enumerate(items, 1):
        where = f"owner-pages, запись {n}"
        unknown = sorted(set(item) - _KEYS)
        if unknown:
            raise OwnerPagesError(f"{where}: неизвестные ключи {unknown}")
        org, url, kind = str(item.get("org", "")), str(item.get("url", "")), str(item.get("kind", ""))
        pdf_pages, own_site = item.get("pdf_pages"), item.get("own_site", False)
        if not _ORG.match(org):
            raise OwnerPagesError(f"{where}: org {org!r} — нужен id юрлица из базы: ru:<ИНН>, xx:<страна>:<номер>, "
                                  "nm:<страна>:<ключ> или lei:<LEI>")
        if not url.startswith("https://"):
            raise OwnerPagesError(f"{where}: url должен начинаться с https://")
        if kind not in KINDS:
            raise OwnerPagesError(f"{where}: kind {kind!r} — нужен один из {list(KINDS)}")
        year = item.get("report_year")
        if year is not None and (kind != "company_report" or type(year) is not int or not 1900 <= year <= 9999):
            raise OwnerPagesError(f"{where}: report_year — год отчёта только для company_report")
        if not isinstance(own_site, bool):
            raise OwnerPagesError(f"{where}: own_site — true или false, а не {own_site!r}")
        if own_site and kind != "company_report":
            raise OwnerPagesError(f"{where}: own_site = true допустим только с kind = \"company_report\"")
        if pdf_pages is not None:
            try:
                page_range(str(pdf_pages))
            except PageTextError as exc:
                raise OwnerPagesError(f"{where}: {exc}") from exc
        text_from = item.get("text_from")
        if text_from is not None and not (isinstance(text_from, str) and text_from.strip()
                                          and "\n" not in text_from.strip()):
            raise OwnerPagesError(f"{where}: text_from — непустая строка без переводов строки")
        group = item.get("subsidiary_of")
        if group is not None:
            if not (isinstance(group, dict) and set(group) == {"name", "country"} and isinstance(group["name"], str)
                    and group["name"].strip() and _COUNTRY.match(str(group["country"]))):
                raise OwnerPagesError(f'{where}: subsidiary_of — таблица {{ name = "…", country = "CH" }}')
            if kind != "company_report" or own_site:
                raise OwnerPagesError(f'{where}: subsidiary_of — только отчёт группы: kind = "company_report" без '
                                      "own_site")
            group = (group["name"].strip(), group["country"])
        if (org, url) in seen:
            raise OwnerPagesError(f"{where}: страница {url} для {org} уже есть")
        seen.add((org, url))
        pages.append(OwnerPage(org, url, kind, str(pdf_pages) if pdf_pages is not None else None,
                               str(item.get("note", "")), own_site, text_from.strip() if text_from else None, group, year))
    return pages


def load(path: Path) -> list[OwnerPage]:
    """Файла нет — страниц нет (шаг gaps ничего не читает); ошибка в файле — OwnerPagesError с номером записи."""
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise OwnerPagesError(f"{path.name}: {exc}") from exc
    return parse(data)


def by_org(pages: list[OwnerPage]) -> dict[str, list[OwnerPage]]:
    out: dict[str, list[OwnerPage]] = {}
    for page in pages:
        out.setdefault(page.org, []).append(page)
    return out
