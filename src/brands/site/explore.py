"""Данные представлений (спецификация 2б, раздел 4): /explore/data.json, эго-граф бренда, страницы explore и compare.

Узлы и рёбра в обоих JSON одного вида: узел {id, t, n, u, c, g, x}, ребро {s, r, o, p, l}. Конец цепочки — отдельный
узел на каждое юрлицо: «end:<код>@<юрлицо>».
"""
from __future__ import annotations

from brands.site import market, pages, text
from brands.site.data import Data

RANK = {"registry": 3, "company_report": 2, "press": 1}
UP = ("owner", "chain_end")


def chain_level(brand: dict) -> str:
    """Самый слабый уровень звеньев, определяющих владельца; неподтверждённые владельца не определяют."""
    levels = [s["level"] for c in brand["chains"] for s in c["steps"] if s["level"] in RANK]
    return min(levels, key=RANK.__getitem__) if levels else "none"


def last_change(brand: dict) -> str | None:
    """Дата последней смены верхнего владельца; первое появление владельца в данных — не смена."""
    return max((h["date"] for h in pages.owner_history(brand)), default=None)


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
               "lvl": chain_level(b), "asof": b["as_of"], "stale": b["stale"], "chg": last_change(b),
               "conflict": any(c.get("conflict") for c in b["chains"]), "indirect": b.get("indirect", False),
               "shelf": [c for c, count in b["shelf"].items() if count > 0],
               "basis": sorted({c["start"] for c in b["chains"]}), "incomplete": pages.incomplete(b),
               "companies": sorted(set(b["manufacturers"]) |
                                   {s["ref"] for c in b["chains"] for s in c["steps"]
                                    if s["ref"].startswith("org:") and s["level"] != "unconfirmed"})}
              for b in sorted(d.brands.values(), key=lambda b: b["id"])]
    edges = sorted([e["subject"], e["relation"], _object(e), e["share"], e["level"]]
                   for e in d.edges if e["relation"] != "sold_in")
    codes = sorted({o["country"] for o in d.orgs.values() if o["country"]})
    return {"built": d.built, "shelf_date": d.meta.get("shelf_date"), "dataset_id": d.memo.get("dataset_id"),
            "categories": [d.categories[c] for c in sorted(d.categories)],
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
    orgs.update(x["ref"] for c in brand["chains"] for s in c["steps"] for x in s.get("combined", ()))
    for org in sorted(orgs):
        for e in d.by_subject.get(org, []):
            if e["relation"] in UP:
                edges[(e["subject"], e["relation"], e["object"])] = e
    links = [{"s": s, "r": r, "o": _object(e), "p": e["share"], "l": e["level"]}
             for (s, r, o), e in sorted(edges.items())]
    ids = sorted({ref} | {x for link in links for x in (link["s"], link["o"])})
    category = next((c for c in brand["categories"] if c in d.categories), None)
    nodes = [_node(d, i) for i in ids]
    for node in nodes:
        if node.get("g") in d.orgs:
            node["gn"] = d.name(node["g"])
    return {"brand": brand["id"], "nodes": nodes, "edges": links,
            "chains": [[{k: s.get(k) for k in ("ref", "kind", "label", "name", "url", "share", "level", "level_label",
                                               "dashed")} for s in pages.chain_view(d, c, ref)["steps"]]
                       for c in brand["chains"]],
            # оговорки карточки: сравнение не выдаёт цепочку от этикетки или устаревшую за доказанную и свежую
            "answer": pages.answer_basis(brand),
            "shelf_date": d.meta.get("shelf_date"),
            "shelf": {c: {"name": d.categories[c]["name"], "url": d.category_url(c), "items": count,
                          "total": market.whole(d, c), "share": text.share(market.pct(count, market.whole(d, c)))}
                      for c, count in brand["shelf"].items() if c in d.categories and market.whole(d, c)},
            "chain_meta": [{"start": c["start"], "open": pages.open_chain(c), "top": c.get("top"),
                            "stop_reason": c.get("stop_reason"), "conflict": bool(c.get("conflict"))} for c in brand["chains"]],
            "category": {"name": d.categories[category]["name"], "url": d.category_url(category)} if category else None}


def explore_page(d: Data) -> dict:
    rows = []
    for b in sorted(d.brands.values(), key=lambda b: (b["name"].casefold(), b["id"])):
        owners = [{**pages.org_link(d, t), "country": text.country_name(d.orgs.get(t, {}).get("country"))}
                  for t in b["tops"]]
        rows.append({"brand": pages.brand_link(d, b["id"]),
                     "categories": [d.categories[c]["name"] for c in b["categories"] if c in d.categories],
                     "makers": [pages.org_link(d, m) for m in b["manufacturers"]], "owners": owners,
                     "as_of": text.ru_date(b["as_of"]), "stale": b["stale"],
                     "basis": ", ".join([pages.START_LABELS[k] for k in sorted({c["start"] for c in b["chains"]})]
                                        or ["Цепочки нет"]) + (" · цепочка не завершена" if pages.incomplete(b) else "")})
    return {"path": "/explore/", "title": "Все бренды: владельцы, категории, страны",
            "description": "Режим изучения: фильтры по категории, владельцу, стране и сети; список, таблица и граф.",
            "rows": rows, "jsonld": [], "indexable": True, "lastmod": d.built}


def _main_category(d: Data, brand: dict) -> str | None:
    return next((c for c in brand["categories"] if c in d.categories), None)


def _pair(d: Data, a: str, b: str, note: str) -> dict:
    return {"href": f"/compare/#a={a}&b={b}", "a": d.brands[a]["name"], "b": d.brands[b]["name"], "note": note}


def compare_examples(d: Data, limit: int = 4) -> list[dict]:
    """Примеры пар для /compare/: по две крупнейшие группы (две их марки из разных ниш) и ниши (марки двух разных
    верхних владельцев). Марки с цепочкой от знака — вперёд: их совпадение говорит об общем праве на марку."""
    def order(ids):
        return sorted(ids, key=lambda b: (not any(c["start"] == "trademark" for c in d.brands[b]["chains"]),
                                          d.brands[b]["name"].casefold(), b))

    pairs = []
    groups = sorted((g for g in d.groups if g in d.orgs),
                    key=lambda g: (-len(d.groups[g]["brands"]), d.name(g).casefold(), g))
    for top in groups[:2]:
        ids = order(b for b in d.groups[top]["brands"] if b in d.brands and _main_category(d, d.brands[b]))
        if not ids:
            continue
        first, cat = ids[0], _main_category(d, d.brands[ids[0]])
        other = next((b for b in ids if _main_category(d, d.brands[b]) != cat), None)
        if other:
            names = (d.categories[cat]["name"], d.categories[_main_category(d, d.brands[other])]["name"])
            pairs.append(_pair(d, first, other, f"Одна группа — {d.name(top)}, разные ниши: «{names[0]}» и «{names[1]}»"))
    niches = []
    for c in sorted(d.categories):
        rows = pages.category_groups(d, c)
        if d.categories[c].get("parent") and len(rows) >= 2:
            niches.append((-sum(len(ids) for _, ids in rows), d.categories[c]["name"].casefold(), c, rows))
    for _, _, c, rows in sorted(niches)[:2]:
        (top_a, ids_a), (top_b, ids_b) = rows[:2]
        first = order(ids_a)[0]
        other = next((b for b in order(ids_b) if not set(d.brands[b]["tops"]) & set(d.brands[first]["tops"])), None)
        if other:
            pairs.append(_pair(d, first, other, f"Одна ниша — «{d.categories[c]['name']}», разные верхние владельцы: "
                                                f"{d.name(top_a)} и {d.name(top_b)}"))
    seen, out = set(), []
    for p in pairs:
        if p["href"] not in seen:
            seen.add(p["href"])
            out.append(p)
    return out[:limit]


def compare_page(d: Data) -> dict:
    return {"path": "/compare/", "title": "Сравнить два бренда",
            "description": "Две цепочки владения рядом и общий владелец, если он есть.",
            "examples": compare_examples(d), "jsonld": [], "indexable": False, "lastmod": d.built}
