"""Данные представлений (спецификация 2б, раздел 4): /explore/data.json, эго-граф бренда, страницы explore и compare.

Узлы и рёбра в обоих JSON одного вида: узел {id, t, n, u, c, g, x}, ребро {s, r, o, p, l}. Конец цепочки — отдельный
узел на каждое юрлицо: «end:<код>@<юрлицо>».
"""
from __future__ import annotations

from brands import resolve
from brands.site import pages, text
from brands.site.data import Data

RANK = {"registry": 3, "company_report": 2, "press": 1}
UP = ("owner", "chain_end")


def chain_level(brand: dict) -> str:
    """Самый слабый уровень звеньев, определяющих владельца; неподтверждённые владельца не определяют."""
    levels = [s["level"] for c in brand["chains"] for s in c["steps"] if s["level"] in RANK]
    return min(levels, key=RANK.__getitem__) if levels else "none"


def last_change(brand: dict) -> str | None:
    """Дата последней смены верхнего владельца; первое появление владельца в данных — не смена."""
    return max((h["date"] for h in brand["history"] if h["before"]), default=None)


def end_node_id(code_ref: str, org_ref: str) -> str:
    return f"{code_ref}@{org_ref}"


def _object(e: dict) -> str:
    return end_node_id(e["object"], e["subject"]) if e["relation"] == "chain_end" else e["object"]


def _org(d: Data, ref: str) -> dict:
    org = d.orgs[ref]
    return {"n": d.name(ref), "c": org["country"] or "", "u": d.org_url(ref), "s": org["slug"], "g": org["top"],
            "x": org["status"] == "liquidated", "i": org["inn"] or ""}


def explore_data(d: Data) -> dict:
    brands = [{"id": b["id"], "n": b["name"], "u": d.brand_url(b["id"]), "cat": b["categories"],
               "ret": b["retailers"], "pl": b["private_label_of"], "tops": b["tops"], "makers": b["manufacturers"],
               "lvl": chain_level(b), "asof": b["as_of"], "stale": b["stale"], "chg": last_change(b)}
              for b in sorted(d.brands.values(), key=lambda b: b["id"])]
    edges = sorted([e["subject"], e["relation"], _object(e), e["share"], e["level"]]
                   for e in d.edges if e["relation"] != "sold_in")
    codes = sorted({o["country"] for o in d.orgs.values() if o["country"]})
    return {"built": d.built, "categories": [d.categories[c] for c in sorted(d.categories)],
            "retailers": d.meta["retailers"], "ends": text.END_LABELS,
            "countries": {c: text.country_name(c) for c in codes},
            "orgs": {ref: _org(d, ref) for ref in sorted(d.orgs)}, "brands": brands, "edges": edges}


def _node(d: Data, ref: str) -> dict:
    kind, _, rest = ref.partition(":")
    if kind == "brand":
        b = d.brands.get(rest)
        return {"id": ref, "t": "brand", "n": b["name"] if b else rest, "u": d.brand_url(rest) if b else None,
                "g": (b["tops"] or [None])[0] if b else None}
    if kind == "tm":
        return {"id": ref, "t": "tm", "n": f"№ {rest}", "u": d.trademarks.get(ref, {}).get("card_url")}
    if kind == "end":
        code, _, org = rest.partition("@")
        return {"id": ref, "t": "end", "n": text.END_LABELS.get(code, code), "u": None, "g": d.orgs.get(org, {}).get("top")}
    if ref in d.orgs:
        return {"id": ref, "t": "org", **{k: v for k, v in _org(d, ref).items() if k in ("n", "c", "u", "g", "x")}}
    return {"id": ref, "t": "org", "n": d.name(ref), "u": None}


def brand_graph(d: Data, brand: dict) -> dict:
    """Эго-граф бренда: его знаки и производители, юрлица цепочек, у каждого юрлица — прямые владельцы и концы."""
    ref = f"brand:{brand['id']}"
    edges = {(e["subject"], e["relation"], e["object"]): e for e in d.by_subject.get(ref, [])
             if e["relation"] != "sold_in"}
    orgs = {e["object"] for e in edges.values() if e["relation"] == "manufacturer"}
    for tm in [e["object"] for e in edges.values() if e["relation"] == "uses_trademark"]:
        for h in d.by_subject.get(tm, []):
            edges[(h["subject"], h["relation"], h["object"])] = h
            orgs.add(h["object"])
    orgs |= {s["ref"] for c in brand["chains"] for s in c["steps"] if s["ref"].startswith("org:")}
    for org in sorted(orgs):
        for e in d.by_subject.get(org, []):
            if e["relation"] in UP:
                edges[(e["subject"], e["relation"], e["object"])] = e
    links = [{"s": s, "r": r, "o": _object(e), "p": e["share"], "l": e["level"]}
             for (s, r, o), e in sorted(edges.items())]
    ids = sorted({ref} | {x for link in links for x in (link["s"], link["o"])})
    category = next((c for c in brand["categories"] if c in d.categories), None)
    return {"brand": brand["id"], "nodes": [_node(d, i) for i in ids], "edges": links,
            "chains": [[{k: s.get(k) for k in ("ref", "kind", "label", "name", "url", "share", "level", "level_label",
                                               "dashed")} for s in pages.chain_view(d, c, ref)["steps"]]
                       for c in brand["chains"]],
            # оговорки карточки (pages.brand_page, answer): сравнение не выдаёт цепочку от этикетки или устаревшую
            # за доказанную и свежую
            "answer": {"as_of": text.ru_date(brand["as_of"]), "stale": brand["stale"],
                       "by_maker": any(c["start"] == "manufacturer" for c in brand["chains"]),
                       "joint": any(c["joint"] for c in brand["chains"])},
            "chain_meta": [{"start": c["start"], "open": _open(c)} for c in brand["chains"]],
            "category": {"name": d.categories[category]["name"], "url": d.category_url(category)} if category else None}


def _open(chain: dict) -> bool:
    """Цепочка не доведена до конца: конец из тех, что ещё заполняются (не исследовано, акционеры не раскрыты,
    иностранный владелец не прослежен), или конца нет вовсе (кроме совместного владения)."""
    ends = [s["ref"] for s in chain["steps"] if s["kind"] == "end"]
    return any(e in resolve.FILLABLE for e in ends) or (not ends and not chain["joint"])


def explore_page(d: Data) -> dict:
    rows = []
    for b in sorted(d.brands.values(), key=lambda b: (b["name"].casefold(), b["id"])):
        owners = [{**pages.org_link(d, t), "country": text.country_name(d.orgs.get(t, {}).get("country"))}
                  for t in b["tops"]]
        rows.append({"brand": pages.brand_link(d, b["id"]),
                     "categories": [d.categories[c]["name"] for c in b["categories"] if c in d.categories],
                     "makers": [pages.org_link(d, m) for m in b["manufacturers"]], "owners": owners,
                     "as_of": text.ru_date(b["as_of"])})
    return {"path": "/explore/", "title": "Все бренды: владельцы, категории, страны",
            "description": "Режим изучения: фильтры по категории, владельцу, стране и сети; список, таблица и граф.",
            "rows": rows, "jsonld": [], "indexable": True, "lastmod": d.built}


def compare_page(d: Data) -> dict:
    return {"path": "/compare/", "title": "Сравнить два бренда",
            "description": "Две цепочки владения рядом и общий владелец, если он есть.",
            "jsonld": [], "indexable": False, "lastmod": d.built}
