"""Контексты страниц: из выгрузки — в готовые для шаблонов подписи и ссылки. Порядок всех списков задан."""
from __future__ import annotations

from collections import defaultdict

from brands.site import text
from brands.site.data import Data

RELATIONS = {"owner": "владелец", "holder": "правообладатель", "manufacturer": "производитель",
             "uses_trademark": "товарный знак", "sold_in": "продаётся в сети"}
ACTIONS = {"added": "Добавлено", "removed": "Снято", "changed": "Изменено"}
NOT_RESEARCHED = {"kind": "end", "ref": None, "label": text.STEP_KINDS["end"],
                  "name": text.END_LABELS["not_researched"], "url": None, "level": None, "level_label": "", "share": "",
                  "since": "", "note": "", "sources": [], "dashed": False, "edge": None, "rechecked": ""}
STEP_RELATION = {"trademark": "uses_trademark", "holder": "holder", "manufacturer": "manufacturer",
                 "owner": "owner", "end": "chain_end"}
JOINT_END = {**NOT_RESEARCHED, "name": "Контролирующего участника нет — совместное владение"}


def org_link(d: Data, ref: str) -> dict:
    return {"name": d.name(ref), "url": d.org_url(ref)}


def brand_link(d: Data, brand_id: str) -> dict:
    return {"name": d.brands[brand_id]["name"], "url": d.brand_url(brand_id)}


def _by_name(d: Data, brand_ids) -> list[str]:
    return sorted(brand_ids, key=lambda b: (d.brands[b]["name"].casefold(), b))


def source_view(d: Data, source_id: int) -> dict:
    s = d.sources[source_id]
    archived = s["link_status"] in ("dead", "archived") and bool(s["archive_url"])
    return {"publisher": text.publisher_name(s["publisher"]),
            "date": text.ru_date(s["published_at"] or s["retrieved_at"]),
            "url": s["archive_url"] if archived else s["url"], "archived": archived}


def _sources(d: Data, ids) -> list[dict]:
    return [source_view(d, sid) for sid in ids if sid in d.sources]


def step_view(d: Data, step: dict, top_country: str | None) -> dict:
    kind, ref, level = step["kind"], step["ref"], step["level"]
    view = {"kind": kind, "ref": ref, "label": text.STEP_KINDS[kind], "level": level, "level_label": text.LEVELS[level],
            "share": text.pct(step["share"]), "since": text.ru_date(step["since"]), "note": "",
            "sources": _sources(d, step["sources"]), "dashed": level == "unconfirmed"}
    if kind == "trademark":
        mark = d.trademarks.get(ref, {})
        view.update(name=f"№ {ref[3:]}", url=mark.get("card_url"),
                    note=text.TM_STATUS.get(mark.get("status"), ""))
    elif kind == "end":
        view.update(name=text.end_label(ref[4:], step["share"], top_country), url=None, share="")
    else:
        view.update(name=d.name(ref), url=d.org_url(ref),
                    note=text.country_name(d.orgs.get(ref, {}).get("country")))
    return view


def chain_view(d: Data, chain: dict, brand_ref: str) -> dict:
    """Шаги цепочки; у каждого — звено «предыдущий шаг → этот» (первый шаг — от бренда) для формы и перепроверки."""
    top = d.orgs.get(chain["top"], {})
    steps, subject = [], brand_ref
    for s in chain["steps"]:
        steps.append({**step_view(d, s, top.get("country")), **d.edge(subject, STEP_RELATION[s["kind"]], s["ref"])})
        if s["kind"] != "end":
            subject = s["ref"]
    if not steps or steps[-1]["kind"] != "end":
        steps.append(dict(JOINT_END if chain["joint"] else NOT_RESEARCHED))
    joint = [{**org_link(d, o["ref"]), "share": text.pct(o["share"])}
             for o in top.get("owners", []) if o["level"] != "unconfirmed"] if chain["joint"] else []
    return {"by_maker": chain["start"] == "manufacturer", "steps": steps, "joint": joint}


def unconfirmed_view(d: Data, brand: dict) -> list[dict]:
    """Неподтверждённые связи вокруг бренда: знаки со страниц без подтверждения и владельцы звеньев из одной статьи."""
    items = []
    for tm in brand["trademarks"]:
        if tm["level"] == "unconfirmed":
            mark = d.trademarks.get(tm["ref"], {})
            holder = mark.get("holder")
            items.append({"what": f"Товарный знак № {tm['ref'][3:]}", "what_url": mark.get("card_url"),
                          "relation": "правообладатель",
                          "who": d.name(holder) if holder else "неизвестен", "who_url": d.org_url(holder),
                          **d.edge(f"brand:{brand['id']}", "uses_trademark", tm["ref"])})
    refs = sorted({s["ref"] for c in brand["chains"] for s in c["steps"] if s["ref"].startswith("org:")})
    for ref in refs:
        for owner in d.orgs.get(ref, {}).get("owners", []):
            if owner["level"] == "unconfirmed":
                items.append({"what": d.name(ref), "what_url": d.org_url(ref), "relation": "возможный владелец",
                              "who": d.name(owner["ref"]), "who_url": d.org_url(owner["ref"]),
                              **d.edge(ref, "owner", owner["ref"])})
    return items


def category_groups(d: Data, category_id: str) -> list[tuple[str, list[str]]]:
    """Группы категории (с подкатегориями) и их бренды: по убыванию числа брендов, затем по названию.
    Считается раз на категорию: «Конкуренты» на карточке каждого бренда берут готовый список."""
    key = ("category_groups", category_id)
    if key not in d.memo:
        d.memo[key] = _category_groups(d, category_id)
    return d.memo[key]


def _category_groups(d: Data, category_id: str) -> list[tuple[str, list[str]]]:
    ids = d.category_ids(category_id)
    by_top: dict[str, set[str]] = defaultdict(set)
    for b in d.brands.values():
        if set(b["categories"]) & ids:
            for top in b["tops"]:
                by_top[top].add(b["id"])
    rows = [(top, _by_name(d, brands)) for top, brands in by_top.items()]
    return sorted(rows, key=lambda r: (-len(r[1]), d.name(r[0]).casefold(), r[0]))


def _same_owner(d: Data, brand: dict, limit: int = 10) -> list[dict]:
    blocks, own_categories = [], set(brand["categories"])
    for top in brand["tops"]:
        group = d.groups.get(top)
        others = [b for b in (group["brands"] if group else []) if b != brand["id"] and b in d.brands]
        if not others:
            continue
        others.sort(key=lambda b: (not set(d.brands[b]["categories"]) & own_categories,
                                   d.brands[b]["name"].casefold(), b))
        blocks.append({"group": {"name": d.name(top), "url": d.group_url(top)}, "total": len(group["brands"]),
                       "brands": [brand_link(d, b) for b in others[:limit]]})
    return blocks


def _competitors(d: Data, brand: dict, limit: int = 5) -> list[dict]:
    out, tops = [], set(brand["tops"])
    for category_id in (c for c in brand["categories"] if c in d.categories):
        rows = [r for r in category_groups(d, category_id) if r[0] not in tops][:limit]
        if rows:
            out.append({"category": {"name": d.categories[category_id]["name"], "url": d.category_url(category_id)},
                        "groups": [{"group": {"name": d.name(top), "url": d.group_url(top)}, "total": len(ids),
                                    "brands": [brand_link(d, b) for b in ids[:3]]} for top, ids in rows]})
    return out


def brand_page(d: Data, brand: dict, base: str) -> dict:
    path = d.brand_url(brand["id"])
    owners = [{**org_link(d, t), "country": text.country_name(d.orgs.get(t, {}).get("country"))}
              for t in brand["tops"]]
    jsonld = [{"@context": "https://schema.org", "@type": "Brand", "name": brand["name"], "url": base + path}]
    jsonld += [{"@context": "https://schema.org", "@type": "Organization", "name": o["name"], "url": base + o["url"],
                "brand": {"@type": "Brand", "name": brand["name"]}} for o in owners if o["url"]]
    return {
        "path": path, "title": f"Кому принадлежит «{brand['name']}»", "brand": brand,
        "description": (f"«{brand['name']}»: верхний владелец — {', '.join(o['name'] for o in owners)}."
                        if owners else f"«{brand['name']}»: владелец не установлен."),
        "categories": [{"name": d.categories[c]["name"], "url": d.category_url(c)}
                       for c in brand["categories"] if c in d.categories],
        "answer": {"owners": owners, "as_of": text.ru_date(brand["as_of"]), "stale": brand["stale"],
                   "by_maker": any(c["start"] == "manufacturer" for c in brand["chains"]),
                   "joint": any(c["joint"] for c in brand["chains"])},
        "private_label": [d.meta["retailers"].get(r, r) for r in brand["private_label_of"]],
        "chains": [chain_view(d, c, f"brand:{brand['id']}") for c in brand["chains"]],
        "unconfirmed": unconfirmed_view(d, brand),
        "makers": [org_link(d, m) for m in brand["manufacturers"]],
        "same_owner": _same_owner(d, brand),
        "competitors": _competitors(d, brand),
        # только смены: первое появление владельца в данных (before пуст) — не смена и не дата сделки
        "history": [{"date": text.ru_date(h["date"]), "before": [org_link(d, r) for r in h["before"]],
                     "after": [org_link(d, r) for r in h["after"]]} for h in brand["history"] if h["before"]],
        # lastmod — самая свежая проверка звеньев (as_of — самая старая, она для «по данным на»)
        "jsonld": jsonld, "indexable": brand["indexable"],
        "lastmod": max((s["checked_at"][:10] for c in brand["chains"] for s in c["steps"]), default=d.built),
    }


def company_page(d: Data, org: dict, base: str) -> dict:
    ref, path = org["id"], d.org_url(org["id"])
    details = [("Страна", text.country_name(org["country"])), ("ИНН", org["inn"]), ("ОГРН", org["ogrn"]),
               ("LEI", org["lei"]), ("Статус", "ликвидировано" if org["status"] == "liquidated" else "действует")]
    owners = [{**org_link(d, o["ref"]), "share": text.pct(o["share"]), "level": o["level"],
               "level_label": text.LEVELS[o["level"]], "since": text.ru_date(o["since"]),
               "sources": _sources(d, o["sources"]), "dashed": o["level"] == "unconfirmed",
               **d.edge(ref, "owner", o["ref"])} for o in org["owners"]]
    jsonld = {"@context": "https://schema.org", "@type": "Organization", "name": org["name"], "url": base + path}
    if org["inn"]:
        jsonld["taxID"] = org["inn"]
    if org["lei"]:
        jsonld["leiCode"] = org["lei"]
    parents = [{"@type": "Organization", "name": o["name"], "url": base + o["url"]}
               for o in owners if o["url"] and not o["dashed"]]
    if parents:
        jsonld["parentOrganization"] = parents
    return {
        "path": path, "title": org["name"], "org": org,
        "description": f"{org['name']}: владельцы, дочерние компании, товарные знаки и бренды.",
        "details": [(k, v) for k, v in details if v],
        "group": {"name": org["name"], "url": d.group_url(ref)} if ref in d.groups else None,
        "owners": owners,
        "ends": [{"label": text.end_label(e["code"], e["share"], org["country"]), "level": e["level"],
                  "level_label": text.LEVELS[e["level"]], "sources": _sources(d, e["sources"]),
                  **d.edge(ref, "chain_end", f"end:{e['code']}")} for e in org["ends"]],
        "children": [{**org_link(d, c), "share": text.pct(share)} for c, share in _children(d, ref)],
        "trademarks": [{"reg_no": t[3:], "url": d.trademarks.get(t, {}).get("card_url"),
                        "status": text.TM_STATUS.get(d.trademarks.get(t, {}).get("status"), ""),
                        "reg_date": text.ru_date(d.trademarks.get(t, {}).get("reg_date")),
                        "expiry_date": text.ru_date(d.trademarks.get(t, {}).get("expiry_date"))}
                       for t in org["trademarks"]],
        "brands": [brand_link(d, b) for b in _by_name(d, [b for b in org["brands"] if b in d.brands])],
        "jsonld": [jsonld], "indexable": ref in d.strong, "lastmod": d.checked.get(ref, d.built),
    }


def _children(d: Data, ref: str) -> list[tuple[str, float | None]]:
    """Дочерние юрлица с долей ref в них; связь «не подтверждено» структуру группы не определяет."""
    out = []
    for child in d.orgs.get(ref, {}).get("children", []):
        edge = next((o for o in d.orgs.get(child, {}).get("owners", []) if o["ref"] == ref), None)
        if edge and edge["level"] != "unconfirmed":
            out.append((child, edge["share"]))
    return sorted(out, key=lambda c: (d.name(c[0]).casefold(), c[0]))


def _tree(d: Data, ref: str, seen: set[str]) -> list[dict]:
    """Дочерние юрлица вниз от ref; уже посещённое не обходится повторно — цикл A → B → A не зацикливает."""
    nodes = []
    for child, share in _children(d, ref):
        if child in seen:
            continue
        seen.add(child)
        nodes.append({**org_link(d, child), "share": text.pct(share), "children": _tree(d, child, seen)})
    return nodes


def group_page(d: Data, ref: str, base: str) -> dict:
    group, org = d.groups[ref], d.orgs[ref]
    # категория, которой больше нет в конфиге, пропускается: её страница не собирается
    categories = sorted((c for c in group["by_category"] if c in d.categories),
                        key=lambda c: (d.categories[c]["name"], c))
    return {
        "path": d.group_url(ref), "title": f"{org['name']}: бренды и компании группы", "org": org,
        "description": f"Бренды и компании группы {org['name']}.",
        "company": org_link(d, ref), "total": text.plural(len(group["brands"]), ("бренд", "бренда", "брендов")),
        "by_category": [{"category": {"name": d.categories[c]["name"], "url": d.category_url(c)},
                         "brands": [brand_link(d, b) for b in _by_name(d, group["by_category"][c])]}
                        for c in categories],
        "tree": _tree(d, ref, {ref}),
        "jsonld": [], "indexable": ref in d.strong, "lastmod": d.checked.get(ref, d.built),
    }


def category_page(d: Data, category_id: str, base: str) -> dict:
    cat = d.categories[category_id]
    ids = d.category_ids(category_id)
    brands = [b for b in d.brands.values() if set(b["categories"]) & ids]
    rows = category_groups(d, category_id)
    unknown = sorted(b["id"] for b in brands if not b["tops"])
    concentration = ""
    if brands and rows:
        n = min(5, len(rows))
        covered = set().union(*(set(ids_) for _, ids_ in rows[:n]))
        lead = text.plural(n, ("крупнейшая группа владеет", "крупнейшие группы владеют", "крупнейших групп владеют"))
        concentration = f"{lead} {round(100 * len(covered) / len(brands))}% брендов категории"
        if unknown:
            concentration += f"; у {text.plural(len(unknown), ('бренда', 'брендов', 'брендов'))} владелец не установлен"
    return {
        "path": d.category_url(category_id), "title": f"{cat['name']}: кому принадлежат бренды", "category": cat,
        "description": f"{cat['name']}: группы-владельцы и их бренды.",
        "parent": ({"name": d.categories[cat["parent"]]["name"], "url": d.category_url(cat["parent"])}
                   if cat["parent"] in d.categories else None),
        "children": [{"name": c["name"], "url": d.category_url(c["id"])}
                     for c in d.categories.values() if c["parent"] == category_id],
        "groups": [{"group": {"name": d.name(top), "url": d.group_url(top)}, "count": len(ids_),
                    "brands": [brand_link(d, b) for b in ids_]} for top, ids_ in rows],
        "unknown": [brand_link(d, b) for b in _by_name(d, unknown)],
        "concentration": concentration,
        "jsonld": [], "indexable": True, "lastmod": d.built,
    }


def _chain_length(brand: dict) -> int:
    return max((len(c["steps"]) for c in brand["chains"]
                if all(s["level"] != "unconfirmed" for s in c["steps"])), default=0)


def describe_change(d: Data, change: dict) -> dict:
    """Изменение человеческим языком и ссылка на страницу, к которой оно относится."""
    def label(ref: str) -> str:
        return f"«{d.name(ref)}»" if ref.startswith("brand:") else d.name(ref)

    if change["kind"] == "top":
        brand = f"«{d.name('brand:' + change['brand'])}»"
        before = ", ".join(d.name(r) for r in change["before"])
        after = ", ".join(d.name(r) for r in change["after"])
        if change["change"] == "added":
            line = f"{brand}: верхний владелец — {after}"
        elif change["change"] == "removed":
            line = f"{brand}: верхний владелец больше не установлен (был {before})"
        else:
            line = f"{brand}: верхний владелец — {after} вместо {before}"
        url = d.brand_url(change["brand"]) if change["brand"] in d.brands else None
        key = f"top:{change['brand']}"
    else:
        relation, subject, obj = change["relation"], change["subject"], change["object"]
        phrase = (f"{label(subject)}: {d.name(obj)}" if relation == "chain_end"
                  else f"{label(subject)}: {RELATIONS.get(relation, relation)} — {label(obj)}")

        def state(s: dict | None) -> str:
            if not s:
                return ""
            share = f", {text.pct(s['share'])}" if s["share"] is not None else ""
            return f"{text.LEVELS.get(s['level'], s['level'])}{share}"

        detail = (f"{state(change['before'])} → {state(change['after'])}" if change["change"] == "changed"
                  else state(change["after"] or change["before"]))
        line = f"{ACTIONS[change['change']]}: {phrase} ({detail})"
        if subject.startswith("tm:"):  # у знака своей страницы нет — его показывает страница правообладателя
            url = d.org_url(obj) if relation == "holder" else None
        elif subject.startswith("brand:"):
            url = d.brand_url(subject[6:]) if subject[6:] in d.brands else None
        else:
            url = d.org_url(subject)
        key = f"edge:{subject}|{relation}|{obj}"
    return {"date": text.ru_date(change["date"]), "iso": change["date"], "text": line, "url": url,
            "guid": f"{change['build']}:{key}"}


def changes_page(d: Data, base: str) -> dict:
    days: list[dict] = []
    for change in d.changes:
        item = describe_change(d, change)
        if not days or days[-1]["date"] != item["date"]:
            days.append({"date": item["date"], "items": []})
        days[-1]["items"].append(item)
    return {"path": "/changes/", "title": "Изменения", "description": "Журнал изменений данных о владельцах брендов.",
            "days": days, "jsonld": [], "indexable": False, "lastmod": d.built}  # журнал — noindex (2а, раздел 4)


def home_page(d: Data, base: str) -> dict:
    examples = sorted((b for b in d.brands.values() if _chain_length(b)),
                      key=lambda b: (-_chain_length(b), b["name"].casefold(), b["id"]))[:5]

    def count(category_id: str) -> int:
        ids = d.category_ids(category_id)
        return sum(1 for b in d.brands.values() if set(b["categories"]) & ids)

    roots = [c for c in d.categories.values() if not c["parent"]]
    return {
        "path": "/", "title": "Кому принадлежат бренды с полок магазинов",  # « — Кто владеет» добавляет base.html
        "description": "Цепочки владения брендами с полок российских сетей: от бренда до верхнего владельца, "
                       "с источником и датой у каждого звена.",
        "examples": [{**brand_link(d, b["id"]), "owners": ", ".join(d.name(t) for t in b["tops"])} for b in examples],
        "categories": [{"name": c["name"], "url": d.category_url(c["id"]), "count": count(c["id"]),
                        "children": [{"name": s["name"], "url": d.category_url(s["id"]), "count": count(s["id"])}
                                     for s in d.categories.values() if s["parent"] == c["id"]]} for c in roots],
        "recent": [describe_change(d, c) for c in d.changes[:10]],
        "jsonld": [{"@context": "https://schema.org", "@type": "WebSite", "name": "Кто владеет", "url": base + "/"}],
        "indexable": True, "lastmod": d.built,
    }
