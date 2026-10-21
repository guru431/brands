"""Доля полки: товары владельцев по нишам (спецификация сайта 3, разделы 2 и 4). Числа без форматирования."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from brands.site.data import Data

UNKNOWN = ""  # «владелец не установлен» среди владельцев
# Порог пояснения на странице ниши: товаров в списках последнего обхода больше или меньше, чем в прошлом полном, на
# такую долю — сменился состав выборки (магазины, сбой, перестройка каталога), и сдвиг долей может быть не про
# ассортимент. 20% — заметно больше обычного колебания между обходами одной ниши.
SAMPLE_SHIFT = 0.2


@dataclass(frozen=True)
class Market:
    niches: tuple[str, ...]                          # категории с товарами, в порядке выгрузки
    items: dict[str, float]                          # ниша → товаров
    cells: dict[str, dict[str, dict[str, float]]]    # владелец → ниша → бренд → товаров
    total: float


def market(d: Data) -> Market:
    if "market" not in d.memo:
        d.memo["market"] = _market(d)
    return d.memo["market"]


def _market(d: Data) -> Market:
    cells: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    for brand in d.brands.values():
        tops = [t for t in brand["tops"] if t in d.orgs] or [UNKNOWN]
        for niche, n in brand["shelf"].items():
            if niche in d.categories and n > 0:
                for top in tops:  # несколько верхних владельцев делят товары бренда поровну
                    cells[top][niche][brand["id"]] = n / len(tops)
    items: dict[str, float] = defaultdict(float)
    for by_niche in cells.values():
        for niche, by_brand in by_niche.items():
            items[niche] += sum(by_brand.values())
    return Market(tuple(c for c in d.categories if items.get(c)), dict(items),
                  {owner: {niche: dict(b) for niche, b in by.items()} for owner, by in cells.items()},
                  sum(items.values()))


def pct(part: float, whole: float) -> float:
    return 100 * part / whole if whole else 0.0


def sample_shift(coverage: dict) -> float | None:
    """Изменение числа товаров в списках последнего обхода против прошлого полного: 0.25 — на четверть больше.
    Сравнивать не с чем (итогов обхода нет, полного обхода раньше не было) — None."""
    listed, prev = coverage["listed"], coverage["listed_prev_full"]
    return None if listed is None or not prev else listed / prev - 1


def category_ids(d: Data, category_id: str) -> set[str]:
    """Категория и её подкатегории — один обход на категорию за сборку."""
    key = ("category_ids", category_id)
    if key not in d.memo:
        d.memo[key] = d.category_ids(category_id)
    return d.memo[key]


def niches_of(d: Data, category_id: str) -> list[str]:
    """Ниши категории с товарами: сама ниша или ниши раздела, в порядке выгрузки."""
    ids = category_ids(d, category_id)
    return [n for n in market(d).niches if n in ids]


def whole(d: Data, category_id: str) -> float:
    m = market(d)
    return sum(m.items[n] for n in niches_of(d, category_id))


def _brands(d: Data, owner: str, niches: list[str]) -> list[tuple[str, float]]:
    """Бренды владельца в нишах с числом товаров: по убыванию товаров, затем по названию."""
    totals: dict[str, float] = defaultdict(float)
    for niche in niches:
        for brand_id, n in market(d).cells.get(owner, {}).get(niche, {}).items():
            totals[brand_id] += n
    return sorted(totals.items(), key=lambda b: (-b[1], d.brands[b[0]]["name"].casefold(), b[0]))


def _row(d: Data, owner: str, niches: list[str], total: float) -> dict:
    brands = _brands(d, owner, niches)
    items = sum(n for _, n in brands)
    return {"items": items, "share": pct(items, total), "brands": brands}


def rows(d: Data, category_id: str) -> list[dict]:
    """Владельцы категории (ниши или раздела) по убыванию товаров, затем по названию; pos — место с единицы."""
    key = ("market_rows", category_id)
    if key not in d.memo:
        niches, total = niches_of(d, category_id), whole(d, category_id)
        out = [{"ref": owner, **_row(d, owner, niches, total)} for owner in market(d).cells if owner != UNKNOWN]
        out = sorted((r for r in out if r["items"]), key=lambda r: (-r["items"], d.name(r["ref"]).casefold(), r["ref"]))
        d.memo[key] = [{**r, "pos": i} for i, r in enumerate(out, 1)]
    return d.memo[key]


def unknown(d: Data, category_id: str) -> dict:
    """Товары брендов без установленного владельца: в знаменателе доли они есть, строкой стоят отдельно."""
    return _row(d, UNKNOWN, niches_of(d, category_id), whole(d, category_id))


def _groups(d: Data, brand: dict) -> list[str]:
    return [t for t in brand["tops"] if t in d.orgs]


def split_brands(d: Data) -> set[str]:
    """Бренды с несколькими верхними группами: их товары в долях делятся поровну — договорённость расчёта
    (спецификация сайта 3, раздел 2), а не измеренная доля прав, поставок или продаж."""
    if "split_brands" not in d.memo:
        d.memo["split_brands"] = {b["id"] for b in d.brands.values() if len(_groups(d, b)) > 1}
    return d.memo["split_brands"]


def _category_items(d: Data, brand: dict, niches: list[str]) -> float:
    return sum(n for c, n in brand["shelf"].items() if c in niches and n > 0)


def split(d: Data, category_id: str) -> dict:
    """Сколько товаров категории поделено условно между несколькими группами и у скольких марок."""
    niches = niches_of(d, category_id)
    counts = [_category_items(d, d.brands[b], niches) for b in sorted(split_brands(d))]
    counts = [n for n in counts if n]
    return {"items": float(sum(counts)), "brands": len(counts)}


def single(d: Data, category_id: str) -> dict:
    """Доли без условного деления: только марки с одной установленной группой — и знаменатель только их товары.
    Отдельный вид для сравнения; действующий расчёт (rows) не меняется."""
    niches = niches_of(d, category_id)
    by_owner: dict[str, float] = defaultdict(float)
    unknown_items = 0.0
    for brand in d.brands.values():
        n, groups = _category_items(d, brand, niches), _groups(d, brand)
        if not n or len(groups) > 1:
            continue
        if groups:
            by_owner[groups[0]] += n
        else:
            unknown_items += n
    total = sum(by_owner.values())
    rows = sorted(by_owner.items(), key=lambda r: (-r[1], d.name(r[0]).casefold(), r[0]))
    return {"total": total, "split_items": split(d, category_id)["items"], "unknown_items": unknown_items,
            "rows": [{"ref": ref, "items": n, "share": pct(n, total)} for ref, n in rows]}


def owner_items(d: Data, ref: str) -> float:
    return sum(n for by_brand in market(d).cells.get(ref, {}).values() for n in by_brand.values())


def owner_brands(d: Data, ref: str) -> list[tuple[str, float]]:
    """Бренды владельца с числом товаров на всей полке: по убыванию товаров, затем по названию."""
    return _brands(d, ref, list(market(d).niches))


def ranking(d: Data) -> list[str]:
    """Владельцы по убыванию товаров всей полки, затем по названию. Считается раз за сборку."""
    if "ranking" not in d.memo:
        owners = [o for o in market(d).cells if o != UNKNOWN]
        d.memo["ranking"] = sorted(owners, key=lambda o: (-owner_items(d, o), d.name(o).casefold(), o))
    return d.memo["ranking"]


def rank(d: Data, ref: str) -> int:
    """Место владельца в ranking, с 1; владельцу без товаров — следующее за последним. Словарь — раз за сборку:
    поиск по списку на каждой карточке владельца давал квадрат от числа владельцев."""
    if "rank" not in d.memo:
        d.memo["rank"] = {o: i for i, o in enumerate(ranking(d), 1)}
    return d.memo["rank"].get(ref, len(d.memo["rank"]) + 1)


def all_owners(d: Data) -> list[str]:
    """Все владельцы групп: по убыванию товаров всей полки, затем владельцы без товаров — по числу брендов и
    названию. Порядок страницы «Компании» и карты владельцев."""
    ranked = ranking(d)
    known = set(ranked)
    rest = sorted((ref for ref in d.groups if ref in d.orgs and ref not in known),
                  key=lambda ref: (-len(d.groups[ref]["brands"]), d.name(ref).casefold(), ref))
    return ranked + rest


def owner_niches(d: Data, ref: str) -> list[dict]:
    """Ниши владельца: его строка в нише и число владельцев в ней; по убыванию доли, затем в порядке ниш."""
    out = []
    for niche in market(d).niches:
        table = rows(d, niche)
        row = next((r for r in table if r["ref"] == ref), None)
        if row:
            out.append({**row, "niche": niche, "of": len(table)})
    return sorted(out, key=lambda r: -r["share"])


def matrix(d: Data, section_id: str, limit: int = 10) -> dict | None:
    """Крупнейшие владельцы раздела × его ниши: доля владельца в каждой нише и в разделе. Без товаров — None."""
    niches = niches_of(d, section_id)
    if not niches:
        return None
    m = market(d)

    def cell(owner: str, niche: str) -> float:
        return pct(sum(m.cells.get(owner, {}).get(niche, {}).values()), m.items[niche])

    return {"niches": niches,
            "rows": [{"ref": r["ref"], "share": r["share"], "cells": [cell(r["ref"], n) for n in niches]}
                     for r in rows(d, section_id)[:limit]],
            "unknown": {"share": unknown(d, section_id)["share"], "cells": [cell(UNKNOWN, n) for n in niches]}}
