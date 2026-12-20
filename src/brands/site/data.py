"""Выгрузка конвейера в памяти: справочники, адреса страниц и подписи ссылок."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from brands.export import CONTRACT
from brands.norm import match_key
from brands.resolve import edge_id
from brands.site.text import END_LABELS, ru_date, web_url

STRONG_LEVELS = {"registry", "company_report"}


def _read(export_dir: Path, name: str):
    return json.loads((export_dir / f"{name}.json").read_text(encoding="utf-8"))


def edge_key(subject: str, relation: str, obj: str) -> str:
    return f"{subject}|{relation}|{obj}"


@dataclass
class Data:
    meta: dict
    brands: dict[str, dict]       # id бренда → бренд
    orgs: dict[str, dict]         # org:… → юрлицо
    groups: dict[str, dict]       # org:… верхнего владельца → группа
    categories: dict[str, dict]   # id → категория
    trademarks: dict[str, dict]   # tm:… → знак
    sources: dict[int, dict]
    edges: list[dict]
    changes: list[dict]
    strong: set[str] = field(default_factory=set)          # юрлица со связью уровня «реестр» или «отчёт компании»
    checked: dict[str, str] = field(default_factory=dict)  # юрлицо → дата последней проверки его связей
    rechecked: dict[str, str | None] = field(default_factory=dict)  # «субъект|отношение|объект» → дата перепроверки
    by_subject: dict[str, list[dict]] = field(default_factory=dict)  # субъект → его опубликованные связи
    memo: dict = field(default_factory=dict)  # расчёты, общие для многих страниц (группы категории)
    namesakes: dict[str, list[str]] = field(default_factory=dict)  # тёзка → остальные бренды с тем же названием

    @classmethod
    def load(cls, export_dir: Path) -> Data:
        if not (export_dir / "meta.json").is_file():
            raise FileNotFoundError(f"нет выгрузки в {export_dir}: сначала python -m brands export")
        meta = _read(export_dir, "meta")
        if meta.get("contract") != CONTRACT:
            raise ValueError(f"выгрузка по контракту {meta.get('contract')}, сайт ждёт {CONTRACT}: "
                             f"python -m brands export")
        d = cls(meta=meta,
                brands={b["id"]: b for b in _read(export_dir, "brands")},
                orgs={o["id"]: o for o in _read(export_dir, "orgs")},
                groups={g["org"]: g for g in _read(export_dir, "groups")},
                categories={c["id"]: c for c in _read(export_dir, "categories")},
                trademarks={t["id"]: t for t in _read(export_dir, "trademarks")},
                sources={s["id"]: s for s in _read(export_dir, "sources")},
                edges=_read(export_dir, "edges"), changes=_read(export_dir, "changes"))
        # внешние адреса — только http(s): javascript: и прочие схемы не становятся ссылками ни в HTML, ни в JSON
        for s in d.sources.values():
            s["url"], s["archive_url"] = web_url(s["url"]), web_url(s["archive_url"])
        for t in d.trademarks.values():
            t["card_url"] = web_url(t["card_url"])
        for e in d.edges:
            d.rechecked[edge_key(e["subject"], e["relation"], e["object"])] = e["rechecked_at"]
            d.by_subject.setdefault(e["subject"], []).append(e)
            for ref in (e["subject"], e["object"]):
                if ref in d.orgs:
                    if e["level"] in STRONG_LEVELS:
                        d.strong.add(ref)
                    d.checked[ref] = max(d.checked.get(ref, ""), e["checked_at"][:10])
        d.namesakes = _namesakes(d)
        return d

    @property
    def built(self) -> str:
        """Дата данных (последняя сборка с изменениями или более свежее наблюдение полки), а не время сборки: при
        тех же данных — те же байты."""
        return self.meta["data_date"]

    @property
    def report_build(self) -> int:
        return self.meta.get("report_build", self.meta["data_build"])

    def edge(self, subject: str, relation: str, obj: str) -> dict:
        """Звено для формы «Ошибка в этом звене?» и отметки «перепроверено»; неопубликованное — без формы."""
        key = edge_key(subject, relation, obj)
        if key not in self.rechecked:
            return {"edge": None, "rechecked": ""}
        return {"edge": edge_id(key), "rechecked": ru_date(self.rechecked[key]), "build": self.report_build}

    def edge_ids(self) -> list[str]:
        """id всех опубликованных звеньев — список, по которому report.php принимает сообщения."""
        return sorted(edge_id(key) for key in self.rechecked)

    def org_url(self, ref: str | None) -> str | None:
        org = self.orgs.get(ref or "")
        return f"/company/{org['slug']}/" if org else None

    def group_url(self, ref: str) -> str | None:
        return f"/group/{self.orgs[ref]['slug']}/" if ref in self.groups and ref in self.orgs else None

    @staticmethod
    def brand_url(brand_id: str) -> str:
        return f"/brand/{brand_id}/"

    @staticmethod
    def category_url(category_id: str) -> str:
        return f"/category/{category_id}/"

    def name(self, ref: str) -> str:
        """Подпись для ссылки; сущность, которой уже нет в выгрузке (снятая связь), подписывается своим id."""
        kind, _, rest = ref.partition(":")
        if kind == "org" and ref in self.orgs:
            return self.orgs[ref].get("display") or self.orgs[ref]["name"]
        if kind == "brand" and rest in self.brands:
            return self.brands[rest]["name"]
        if kind == "tm":
            return f"знак № {rest}"
        if kind == "retailer":
            return self.meta["retailers"].get(rest, rest)
        if kind == "end":
            return END_LABELS.get(rest, rest)
        return rest

    def category_ids(self, category_id: str) -> set[str]:
        """Категория и все её подкатегории."""
        ids, queue = {category_id}, [category_id]
        while queue:
            parent = queue.pop()
            for c in self.categories.values():
                if c["parent"] == parent and c["id"] not in ids:
                    ids.add(c["id"])
                    queue.append(c["id"])
        return ids


def _namesakes(d: Data) -> dict[str, list[str]]:
    """Тёзки — опубликованные бренды с одним названием (по ключу match_key; конфиг [brand_namesakes]): к названию
    каждого в скобках дописывается главный раздел полки — одна подпись на заголовок, поиск, списки, карту и сканер.
    Возвращает id тёзки → id остальных."""
    by_key: dict[str, list[dict]] = defaultdict(list)
    for b in sorted(d.brands.values(), key=lambda b: b["id"]):
        by_key[match_key(b["name"])].append(b)
    out = {}
    for same in (s for s in by_key.values() if len(s) > 1):
        for b in same:
            out[b["id"]] = [o["id"] for o in same if o is not b]
            section = _main_section(d, b)
            if section:
                name = d.categories[section]["name"]
                b["original_name"] = b["name"]
                b["name"] = f"{b['name']} ({name[:1].lower()}{name[1:]})"
    return out


def _main_section(d: Data, b: dict) -> str | None:
    """Раздел верхнего уровня, где у бренда больше всего товаров полки; без товаров — раздел первой ниши; при равенстве —
    меньший id."""
    def top(c: str) -> str:
        return d.categories[c]["parent"] or c

    items: dict[str, int] = defaultdict(int)
    for c, n in b["shelf"].items():
        if c in d.categories:
            items[top(c)] += n
    if items:
        return min(items, key=lambda s: (-items[s], s))
    return next((top(c) for c in b["categories"] if c in d.categories), None)
