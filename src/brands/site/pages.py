"""Контексты страниц: из выгрузки — в готовые для шаблонов подписи и ссылки. Порядок всех списков задан."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import quote

from brands import resolve
from brands.site import market, ownermap, text, tree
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
BRANDS = ("бренд", "бренда", "брендов")
ITEMS = ("товар", "товара", "товаров")
OWNERS = ("владелец", "владельца", "владельцев")
NICHES = ("ниша", "ниши", "ниш")
ITEMS_IN_CATALOG = ("товар в каталоге", "товара в каталоге", "товаров в каталоге")
# подпись цифры «у трёх крупнейших» на странице ниши, где владельцев меньше трёх
TOP_OWNERS = {0: "у крупнейших владельцев", 1: "у единственного владельца", 2: "у двух владельцев"}
NICHE_BRANDS = 6  # марок владельца в строке ниши; остальные — по ссылке в режим изучения
SHORT_ROWS = 5  # строк короткого рейтинга раздела над матрицей; остальные владельцы — одной строкой


def org_link(d: Data, ref: str) -> dict:
    return {"name": d.name(ref), "url": d.org_url(ref)}


def brand_link(d: Data, brand_id: str, niche: str | None = None) -> dict:
    url = d.brand_url(brand_id)
    if niche and niche in d.brands[brand_id]["shelf"]:
        url += "?cat=" + quote(niche)
    return {"name": d.brands[brand_id]["name"], "url": url}


def _by_name(d: Data, brand_ids) -> list[str]:
    return sorted(brand_ids, key=lambda b: (d.brands[b]["name"].casefold(), b))


def _stat(n: float, forms: tuple[str, str, str]) -> dict:
    """Цифра блока: число и подпись в нужном падеже."""
    value, label = text.amount(n, forms).split(" ", 1)
    return {"value": value, "label": label}


def _retail_owners(d: Data) -> set[str]:
    """Верхние владельцы, в группе которых есть юрлицо сети (конфиг [retailers])."""
    if "retail_owners" not in d.memo:
        d.memo["retail_owners"] = {o["top"] for o in d.orgs.values() if o["retailer"]}
    return d.memo["retail_owners"]


def owner_sub(d: Data, ref: str) -> str:
    """Строка под названием владельца: страна и короткая подпись конца цепочки."""
    org = d.orgs.get(ref, {})
    end = next((text.END_SHORT[e["code"]] for e in org.get("ends", []) if e["code"] in text.END_SHORT), "")
    return " · ".join(part for part in (text.country_name(org.get("country")), end) if part)


def _ties(d: Data, ref: str, items: float, niche: str | None = None) -> list[dict]:
    if not items:
        return []
    peers = ((r["ref"], r["items"]) for r in market.rows(d, niche)) if niche else (
        (r, market.owner_items(d, r)) for r in market.ranking(d))
    return [{"name": d.name(r), "url": d.group_url(r), "count": text.amount(items, ITEMS)}
            for r, value in peers if r != ref and value == items]


def owner_card(d: Data, ref: str) -> dict:
    """Владелец для подборок, списков и шапки группы: место, доля всей полки, бренды и ниши."""
    key = ("owner_card", ref)
    if key not in d.memo:
        ranked = market.ranking(d)
        items = market.owner_items(d, ref)
        lead = market.owner_items(d, ranked[0]) if ranked else 0
        brand_ids = [b for b, _ in market.owner_brands(d, ref)]  # сначала бренды с товарами, по их убыванию
        group = d.groups.get(ref, {"brands": []})
        brand_ids += [b for b in _by_name(d, [b for b in group["brands"] if b in d.brands]) if b not in brand_ids]
        niches = market.owner_niches(d, ref)
        d.memo[key] = {
            "name": d.name(ref), "url": d.group_url(ref), "sub": owner_sub(d, ref),
            "foreign": d.orgs.get(ref, {}).get("kind") == "foreign",
            # сеть, а не завод, который делает для неё собственную марку
            "private": ref in _retail_owners(d) and any(d.brands[b]["kind"] == "private_label" for b in brand_ids),
            "rank": market.rank(d, ref), "ties": _ties(d, ref, items),
            "share": text.share(market.pct(items, market.market(d).total)),
            "bar": round(market.pct(items, lead), 1),
            "brands_n": len(brand_ids), "brands_label": text.plural(len(brand_ids), BRANDS),
            "niches_n": len(niches), "niches_label": text.plural(len(niches), NICHES),
            "brands": [brand_link(d, b) for b in brand_ids],
        }
    return d.memo[key]


def matrix_view(d: Data, section_id: str) -> dict | None:
    """Матрица раздела для шаблона: клетка — текст доли и ступень шкалы; пустая клетка — без текста."""
    mx = market.matrix(d, section_id)
    if mx is None:
        return None

    def cells(values: list[float], colored: bool) -> list[dict]:
        return [{"text": text.share(v) if v > 0 else "", "heat": text.heat(v) if colored else ""} for v in values]

    rows = []
    for r in mx["rows"]:
        card = owner_card(d, r["ref"])
        country = text.country_name(d.orgs.get(r["ref"], {}).get("country"))
        rows.append({"name": card["name"], "url": card["url"],
                     "sub": " · ".join(part for part in (country, card["brands_label"]) if part),
                     "cells": cells(r["cells"], True), "share": text.share(r["share"])})
    return {"id": section_id,
            "niches": [{"name": d.categories[n]["name"], "url": d.category_url(n),
                        "owners": [{"name": d.name(r["ref"]), "url": d.group_url(r["ref"]),
                                    "share": text.share(r["share"]), "items": text.amount(r["items"], ITEMS)}
                                   for r in market.rows(d, n)[:10]]} for n in mx["niches"]],
            "rows": rows,
            "unknown": {"cells": cells(mx["unknown"]["cells"], False), "share": text.share(mx["unknown"]["share"])}}


def niche_tile(d: Data, niche: str) -> dict:
    """Плитка ниши: полоса «лидер — второй — третий — остальные — без владельца» и три первых владельца."""
    table, lost = market.rows(d, niche), market.unknown(d, niche)
    top3 = sum(r["share"] for r in table[:3])
    brands_n = sum(1 for b in d.brands.values() if b["shelf"].get(niche))
    return {"name": d.categories[niche]["name"], "url": d.category_url(niche),
            "meta": f"{text.plural(brands_n, BRANDS)} · {text.plural(round(market.whole(d, niche)), ITEMS)}",
            "split": [round(r["share"], 1) for r in table[:3]] + [round(max(0.0, 100 - top3 - lost["share"]), 1)],
            "unknown": round(lost["share"], 1),
            "leaders": [{"name": d.name(r["ref"]), "share": text.share(r["share"])} for r in table[:3]]}


def source_view(d: Data, source_id: int) -> dict:
    s = d.sources[source_id]
    archived = s["link_status"] in ("dead", "archived") and bool(s["archive_url"])
    return {"publisher": text.publisher_name(s["publisher"]),
            "date": text.ru_date(s["published_at"] or s["retrieved_at"]),
            "url": s["archive_url"] if archived else s["url"], "archived": archived}


def _sources(d: Data, ids, *, distinct: bool = False) -> list[dict]:
    """Источники звена. Одинаковые по издателю и дате (карточки «Магнита» одного дня) показываются одной ссылкой —
    первой, more — сколько ещё таких же; все источники остаются в датасете."""
    seen, out = {}, []
    for sid in ids:
        if sid in d.sources:
            view = source_view(d, sid)
            key = (view["publisher"], view["date"], view["archived"], view["url"] if distinct else None)
            if key not in seen:
                seen[key] = {**view, "more": 0}
                if distinct:
                    cat = d.sources[sid].get("category")
                    if cat in d.categories:
                        seen[key]["category"] = d.categories[cat]["name"]
                out.append(seen[key])
            else:
                seen[key]["more"] += 1
    if distinct:
        out.sort(key=lambda s: s.get("category", ""))
        groups = Counter((s["publisher"], s["date"]) for s in out)
        for i, s in enumerate(out, 1):
            if groups[s["publisher"], s["date"]] > 1:
                sku = re.search(r"/product/(\d+)", s["url"] or "")
                s["detail"] = f"№ {i}" + (f" · товар {sku[1]}" if sku else "")
    return out


def step_view(d: Data, step: dict, top_country: str | None) -> dict:
    kind, ref, level = step["kind"], step["ref"], step["level"]
    view = {"kind": kind, "ref": ref, "label": text.STEP_KINDS[kind], "level": level, "level_label": text.LEVELS[level],
            "share": text.pct(step["share"]), "since": text.ru_date(step["since"]), "note": "",
            "sources": _sources(d, step["sources"], distinct=True), "dashed": level == "unconfirmed"}
    if step.get("checked_at"):
        day = step["checked_at"][:10]
        view.update(checked=text.ru_date(day), stale=step.get("stale", False))
    if kind == "manufacturer" and any(d.sources.get(i, {}).get("kind") == "retailer" for i in step["sources"]):
        view["label_source"] = True
        if level == "company_report":
            view["level_label"] = "по этикетке"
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
    if "declaration_edges" not in d.memo:
        d.memo["declaration_edges"] = {(e["subject"], e["relation"], e["object"]): e
                                       for e in d.edges if e.get("declarations") or e.get("transfers")}
    for s in chain["steps"]:
        relation = STEP_RELATION[s["kind"]]
        evidence = d.memo["declaration_edges"].get((subject, relation, s["ref"]), {})
        transfers = [{**t, "brand": brand_link(d, t["origin"]) if t["origin"] in d.brands
                      else {"name": t["origin"], "url": None},
                      "area": d.categories.get(t["section"], {}).get("name", t["section"]),
                      "url": (d.sources[t["source"]]["url"] + (t["archive"] or "")
                              if d.sources[t["source"]]["url"] else None)}
                     for t in evidence.get("transfers", [])]
        steps.append({**step_view(d, s, top.get("country")), **d.edge(subject, relation, s["ref"]),
                      "declarations": evidence.get("declarations", []), "transfers": transfers})
        if s.get("combined"):
            steps[-1].update(label="Суммарный контроль", edge=None, rechecked="",
                             note="Голоса участников: " + ", ".join(
                                 f"{d.name(x['ref'])} {text.pct(x['share'])}" for x in s["combined"]))
        if s["kind"] != "end":
            subject = s["ref"]
    if not steps or steps[-1]["kind"] != "end" or chain.get("stop_reason") or chain.get("conflict"):
        end = dict(JOINT_END if chain["joint"] else NOT_RESEARCHED)
        if chain.get("conflict"):
            end.update(name="Источники расходятся в том, кто контролирует компанию", url=d.org_url(chain["top"]))
        elif chain.get("stop_reason") == "cycle":
            end["name"] = "Цикл владения — верхняя группа не установлена"
        elif chain.get("stop_reason") == "depth_limit":
            end["name"] = "Цепочка превышает предел проверки"
        steps.append(end)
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
    ids = market.category_ids(d, category_id)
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


def _niche_rivals(d: Data, niche: str, tops: list[str], limit: int = 6) -> dict:
    """Владельцы ниши для блока на карточке бренда: до трёх брендов названиями и доля."""
    ranked = market.rows(d, niche)
    own = [r for r in ranked if r["ref"] in tops][:limit]
    others = [r for r in ranked if r["ref"] not in tops][:limit - len(own)]
    return {"niche": d.categories[niche]["name"], "url": d.category_url(niche),
            "rows": [{"name": d.name(r["ref"]), "url": d.group_url(r["ref"]),
                      "brands": ", ".join(d.brands[b]["name"] for b, _ in r["brands"][:3]),
                      "share": text.share(r["share"])} for r in sorted(own + others, key=lambda row: row["pos"])]}


START_LABELS = {"trademark": "по товарному знаку", "manufacturer": "по производителю с этикетки"}


def _basis(chains: list[dict], views: list[dict]) -> dict | None:
    """Основание и граница знания ответа: с чего начаты цепочки, какого уровня их звенья (без «не подтверждено» — оно
    владельца не определяет) и чем каждая кончается. Без цепочки — None."""
    if not chains:
        return None
    levels = {s["level_label"] for c in views for s in c["steps"] if s["level"] and not s["dashed"]}
    return {"start": list(dict.fromkeys(START_LABELS.get(c["start"], "по цепочке владения") for c in chains)),
            "levels": [label for label in (*text.LEVELS.values(), "по этикетке") if label in levels],
            "by_maker": any(c["start"] == "manufacturer" for c in chains),
            "bound": list(dict.fromkeys(step["name"] for v in views for step in v["steps"]
                                        if step["kind"] == "end"))}


def change_basis(change: dict) -> str:
    kinds = {change.get(side + "_basis") for side in ("before", "after")} - {"none", None}
    if kinds == {"manufacturer"}:
        return "Группа изготовителя по этикетке"
    if kinds == {"trademark"}:
        return "Группа правообладателя знака"
    if kinds:
        return "Изменилось основание ответа — " + " → ".join(
            START_LABELS.get(change[side + "_basis"], "нет цепочки") for side in ("before", "after"))
    return "Верхний владелец"


def owner_history(brand: dict) -> list[dict]:
    return [h for i, h in enumerate(brand["history"]) if i or h["before"]]


SHELF_CAVEAT = "по каталогу «Магнита», не продажи"
FRESH = "(страница обновляется)"  # ссылка ведёт на текущую страницу, а не на снимок справки
ITEMS_GEN = ("товара", "товаров", "товаров")


def _brand_share(brand: dict, url: str, owners: list[dict], basis: dict | None, answer: dict, shelf: list[dict],
                 split: dict | None, private_label: list[str]) -> str:
    """«Скопировать справку» карточки бренда: результат, основание, дата, доля полки с оговоркой и ссылка на
    доказательства. Собирается при сборке — скрипт её только копирует."""
    who = "; ".join(f"{o['name']} ({o['country']})" if o["country"] else o["name"] for o in owners)
    head = f"{answer['label'].lower()} — {who}" if owners else "владелец не установлен"
    lines = [f"«{brand['name']}»: {head}{'; совместное владение' if answer['joint'] else ''}."]
    if answer["conflict"]:
        lines.append("Источники расходятся. Цепочка остановлена на последней подтверждённой компании.")
    if private_label:
        lines.append(f"Собственная марка сети: {', '.join(private_label)}.")
    if basis:
        caveat = " — общий производитель не доказывает прав на марку" if basis["by_maker"] else ""
        levels = f"; звенья — {', '.join(basis['levels'])}" if basis["levels"] else ""
        lines.append(f"Основание: {'; '.join(basis['start'])}{caveat}{levels}.")
    if answer["as_of"]:
        lines.append(f"По данным на {answer['as_of']}{' (устарело)' if answer['stale'] else ''}.")
    if shelf:
        main = shelf[0]
        tail = (f"; товары марки поделены между {split['groups']} поровну, условно" if split else "")
        lines.append(f"Доля полки: {main['share']} ниши «{main['niche']['name']}» ({main['items']}) — "
                     f"{SHELF_CAVEAT}{tail}.")
    lines.append(f"Цепочка и источники {FRESH}: {url}#evidence" if basis else f"Подробнее {FRESH}: {url}")
    return "\n".join(lines)


OTHER_GROUPS = 8  # марок в блоке «Другие группы в нише»; остальные — на странице ниши


def _other_groups(d: Data, brand: dict, tops: list[str], niche: str) -> dict | None:
    """«Другие группы в нише»: марки главной ниши бренда, чья цепочка ведёт к другой верхней группе (ни одной общей),
    с основанием (знак или этикетка), датой и ссылкой на сравнение. Марки без установленной группы — одним числом:
    их «другую группу» установить нельзя, и независимыми они не названы. У бренда без группы блока нет."""
    if not tops:
        return None
    rows, unknown = [], 0
    for b in d.brands.values():
        if b["id"] == brand["id"] or not b["shelf"].get(niche):
            continue
        groups = [t for t in b["tops"] if t in d.orgs]
        if not groups:
            unknown += 1
        elif not set(groups) & set(tops):
            rows.append(b)
    if not rows and not unknown:
        return None
    rows.sort(key=lambda b: (-b["shelf"][niche], b["name"].casefold(), b["id"]))
    return {"niche": {"name": d.categories[niche]["name"], "url": d.category_url(niche)},
            "rows": [{"brand": brand_link(d, b["id"]),
                      "groups": [org_link(d, t) | {"url": d.group_url(t)} for t in b["tops"] if t in d.orgs],
                      "basis": "по производителю" if answer_basis(b)["by_maker"] else "по знаку",
                      "as_of": text.ru_date(b["as_of"]), "stale": b["stale"],
                      "compare": f"/compare/#a={quote(brand['id'])}&b={quote(b['id'])}"} for b in rows[:OTHER_GROUPS]],
            "more": len(rows) - OTHER_GROUPS if len(rows) > OTHER_GROUPS else 0,
            "unknown": {"count": text.plural(unknown, ("марки", "марок", "марок")),
                        "url": f"/explore/#cat={niche}&shelf=unknown"} if unknown else None}


def _brand_split(d: Data, brand: dict, tops: list[str], items: float) -> dict | None:
    """Марка с несколькими верхними группами: её товары в долях полки делятся между ними поровну — показать, что это
    условность расчёта, сколько достаётся каждой и из каких цепочек взялись группы."""
    if len(tops) < 2:
        return None
    return {"groups": f"{len(tops)} группами", "count": len(tops),
            "each": text.amount(items / len(tops), ITEMS) if items else "",
            "chains": [{"start": START_LABELS.get(c["start"], "по цепочке владения"), "top": org_link(d, c["top"])}
                       for c in brand["chains"] if c["top"] in tops]}


def answer_basis(brand: dict) -> dict:
    """Оговорки короткого ответа «кто владеет»: дата «по данным на», «устарело», «по производителю» (общий изготовитель
    не доказывает права на марку) и «совместное владение». Одни и те же у карточки бренда, сравнения
    (explore.brand_graph) и сканера (scan.scan_index)."""
    return {"as_of": text.ru_date(brand["as_of"]), "stale": brand["stale"],
            "conflict": any(c.get("conflict") for c in brand["chains"]),
            "by_maker": any(c["start"] == "manufacturer" for c in brand["chains"]),
            "joint": any(c["joint"] for c in brand["chains"])}


def brand_page(d: Data, brand: dict, base: str) -> dict:
    path = d.brand_url(brand["id"])
    tops = [t for t in brand["tops"] if t in d.orgs]
    order = {n: i for i, n in enumerate(market.market(d).niches)}
    # ниши бренда: по убыванию его товаров, при равенстве — в порядке ниш; первая — главная
    on_shelf = sorted(((n, k) for n, k in brand["shelf"].items() if n in order), key=lambda x: (-x[1], order[x[0]]))
    schemes = []
    for top in tops:
        group = owner_card(d, top)
        scheme = tree.group_tree(d, top, brand["id"])
        schemes.append({"owner": group, "svg": tree.svg(scheme) if scheme else "", "tree": scheme,
                        "map": f"/map/#b={quote(brand['id'])}&g={quote(d.orgs[top]['slug'])}"})
    first_scheme = schemes[0] if schemes else {}
    owners = [{**org_link(d, t), "country": text.country_name(d.orgs[t].get("country"))} for t in tops]
    jsonld = [{"@context": "https://schema.org", "@type": "Brand", "name": brand["name"], "url": base + path}]
    if brand["chains"] and all(c["start"] == "trademark" for c in brand["chains"]):
        jsonld += [{"@context": "https://schema.org", "@type": "Organization", "name": o["name"],
                    "url": base + o["url"]} for o in owners if o["url"]]
    chains = [chain_view(d, c, f"brand:{brand['id']}") for c in brand["chains"]]
    owner = owner_card(d, tops[0]) if tops else None
    answer, basis = {"owners": owners, **answer_basis(brand)}, _basis(brand["chains"], chains)
    starts = {c["start"] for c in brand["chains"] if c.get("top")}
    answer["label"] = ("Группы по изготовителю и правообладателю" if len(starts) > 1 else
                       ("Группы производителей по этикетке" if len(owners) > 1 else "Группа производителя по этикетке")
                       if starts == {"manufacturer"} else
                       ("Группы правообладателей знаков" if len(owners) > 1 else "Группа правообладателя знака")
                       if starts == {"trademark"} else "Сведения о владельце")
    shelf = [{"niche": {"name": d.categories[n]["name"], "url": d.category_url(n)},
              "items": f"{text.plural(k, ITEMS)} из {round(market.whole(d, n))}",
              "share": text.share(market.pct(k, market.whole(d, n)))} for n, k in on_shelf]
    split = _brand_split(d, brand, tops, sum(k for _, k in on_shelf))
    private_label = [d.meta["retailers"].get(r, r) for r in brand["private_label_of"]]
    contexts = [{"id": niche, "name": d.categories[niche]["name"],
                 "rivals": _niche_rivals(d, niche, tops), "other_groups": _other_groups(d, brand, tops, niche),
                 "text": _brand_share(brand, base + path + "?cat=" + quote(niche), owners, basis, answer,
                                      [shelf[i]], split, private_label)}
                for i, (niche, _) in enumerate(on_shelf)]
    return {
        "path": path, "title": f"Кому принадлежит «{brand['name']}»", "brand": brand,
        "description": (f"«{brand['name']}»: "
                        + (("группа производителя по этикетке" if answer["by_maker"] else "группа правообладателя")
                           + f" — {', '.join(o['name'] for o in owners)}." if owners else "владелец не установлен.")),
        "categories": [{"name": d.categories[c]["name"], "url": d.category_url(c)}
                       for c in brand["categories"] if c in d.categories],
        "answer": answer, "basis": basis,
        "share": {"url": base + path,
                  "text": _brand_share(brand, base + path, owners, basis, answer, shelf, split, private_label)},
        # действия под ответом: работают без JS; «Источники» — к цепочке, где у каждого звена источник и дата
        "actions": {"compare": f"/compare/#a={quote(brand['id'])}", "group": owner["url"] if owner else None,
                    "group_label": f"Все марки группы — {owner['brands_n']}" if owner else "",
                    "sources": "#evidence" if chains else None},
        "private_label": private_label,
        "chains": chains,
        "print_sources": [source_view(d, sid) for sid in dict.fromkeys(
            sid for c in brand["chains"] for s in c["steps"] for sid in s["sources"]) if sid in d.sources],
        "print_edition": {"shelf_date": text.ru_date(d.meta.get("shelf_date")),
                          "dataset": d.memo.get("dataset_id", "")},
        "unconfirmed": unconfirmed_view(d, brand),
        "makers": [org_link(d, m) for m in brand["manufacturers"]],
        "namesakes": [{"name": d.brands[i]["name"], "url": d.brand_url(i)} for i in d.namesakes.get(brand["id"], [])],
        "owner": owner,
        "shelf": shelf, "split": split,
        "contexts": contexts, "rivals": contexts[0]["rivals"] if contexts else None,
        "other_groups": contexts[0]["other_groups"] if contexts else None,
        "scheme": first_scheme.get("svg", ""), "scheme_tree": first_scheme.get("tree"), "schemes": schemes,
        "same_owner": _same_owner(d, brand),
        "competitors": _competitors(d, brand),
        # только смены: первое появление владельца в данных (before пуст) — не смена и не дата сделки
        "history": [{"date": text.ru_date(h["date"]), "basis": change_basis(h),
                     "by_maker": "manufacturer" in (h.get("before_basis"), h.get("after_basis")),
                     **{side: [{"name": h.get("names", {}).get(r, d.name(r)), "url": d.org_url(r)} for r in h[side]]
                        for side in ("before", "after")}} for h in owner_history(brand)],
        # lastmod — самая свежая проверка звеньев (as_of — самая старая, она для «по данным на»)
        "jsonld": jsonld, "indexable": brand["indexable"],
        "lastmod": max((s["checked_at"][:10] for c in brand["chains"] for s in c["steps"]), default=d.built),
    }


def company_page(d: Data, org: dict, base: str) -> dict:
    ref, path = org["id"], d.org_url(org["id"])
    details = [("В реестре", org["name"] if org["name"] != d.name(ref) else ""),
               ("Страна", text.country_name(org["country"])), ("ИНН", org["inn"]), ("ОГРН", org["ogrn"]),
               ("LEI", org["lei"]), ("Статус", {"liquidated": "ликвидировано", "active": "действует",
                                               "unknown": "не проверен"}[org["status"]])]
    owners = [{**org_link(d, o["ref"]), "share": text.pct(o["share"]), "level": o["level"],
               "level_label": text.LEVELS[o["level"]], "since": text.ru_date(o["since"]),
               "sources": _sources(d, o["sources"]), "dashed": o["level"] == "unconfirmed",
               **d.edge(ref, "owner", o["ref"])} for o in org["owners"]]
    jsonld = {"@context": "https://schema.org", "@type": "Organization", "name": org["name"], "url": base + path}
    if org["inn"]:
        jsonld["taxID"] = org["inn"]
    if org["lei"]:
        jsonld["leiCode"] = org["lei"]
    parents = [{"@type": "Organization", "name": d.name(o["ref"]), "url": base + d.org_url(o["ref"])}
               for o in org["owners"] if o.get("control") and d.org_url(o["ref"])]
    if parents:
        jsonld["parentOrganization"] = parents
    return {
        "path": path, "title": d.name(ref), "org": org,
        "description": f"{d.name(ref)}: владельцы, дочерние компании, товарные знаки и бренды.",
        "details": [(k, v) for k, v in details if v],
        "group": {"name": org["name"], "url": d.group_url(ref)} if ref in d.groups else None,
        "upper": d.group_url(org["top"]) if org["top"] != ref else None,
        "path_up": [org_link(d, r) for r in org.get("path", [])[1:]],
        "owners": owners,
        "ends": [{"label": text.end_label(e["code"], e["share"], org["country"]), "level": e["level"],
                  "level_label": text.LEVELS[e["level"]], "sources": _sources(d, e["sources"]),
                  **d.edge(ref, "chain_end", f"end:{e['code']}")} for e in org["ends"]],
        "children": [{**org_link(d, c), "share": text.pct(share)} for c, share in _children(d, ref)],
        "participations": [{**org_link(d, child), "share": text.pct(o["share"]), "sources": _sources(d, o["sources"])}
                           for child in org.get("participations", []) if child in d.orgs
                           for o in d.orgs[child]["owners"] if o["ref"] == ref],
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
        if d.orgs.get(child, {}).get("combined_parent") == ref:
            out.append((child, None))
        elif edge and edge["level"] != "unconfirmed":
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
    card, niches = owner_card(d, ref), market.owner_niches(d, ref)
    fresh = {b for n in niches for b, _ in n["brands"]}
    off_shelf = _by_name(d, set(group["brands"]) - fresh)
    lead = niches[0]["share"] if niches else 0.0
    seen, rivals = {ref}, []  # соседи: первые владельцы трёх главных ниш группы
    for n in niches[:3]:
        for r in market.rows(d, n["niche"])[:4]:
            if r["ref"] not in seen:
                seen.add(r["ref"])
                rivals.append(r["ref"])
    scheme = tree.group_tree(d, ref)
    url = base + d.group_url(ref)
    lines = [f"{card['name']}: {card['brands_label']}."]
    if niches:
        total = market.market(d).total
        lines = [f"{card['name']}: {card['brands_label']}, {card['share']} всей полки "
                 f"({text.amount(market.owner_items(d, ref), ITEMS)} из {text.number(total)}) — {SHELF_CAVEAT}.",
                 f"Сильнее всего: «{d.categories[niches[0]['niche']]['name']}» — {text.share(niches[0]['share'])}, "
                 f"№ {niches[0]['pos']} из {niches[0]['of']}."]
    lines.append(f"Данные на {text.ru_date(d.built)}; цепочки и источники — на страницах брендов {FRESH}: {url}")
    return {
        "share": {"url": url, "text": "\n".join(lines)},
        "path": d.group_url(ref), "title": f"{d.name(ref)}: бренды и компании группы", "org": org,
        "description": f"Бренды и компании группы {d.name(ref)}.",
        "card": card, "registry": org["name"] if org["name"] != d.name(ref) else "",
        "stats": [_stat(card["brands_n"], BRANDS), {"value": card["share"], "label": "всей полки"},
                  {"value": str(card["niches_n"]),
                   "label": f"{card['niches_label'].split(' ', 1)[1]} из {len(market.market(d).niches)}"},
                  _stat(market.owner_items(d, ref), ITEMS_IN_CATALOG)],
        "niches": [{"niche": {"name": d.categories[n["niche"]]["name"], "url": d.category_url(n["niche"])},
                    "brands": [{**brand_link(d, b), "items": text.number(d.brands[b]["shelf"][n["niche"]]),
                                "allocated": text.number(k) if k != d.brands[b]["shelf"][n["niche"]] else ""}
                               for b, k in n["brands"]],
                    "share": text.share(n["share"]), "bar": round(market.pct(n["share"], lead), 1),
                    "ties": _ties(d, ref, n["items"], n["niche"]), "pos": f"№ {n['pos']} из {n['of']}"} for n in niches],
        "rivals": [owner_card(d, r) for r in sorted(rivals, key=lambda r: market.rank(d, r))[:6]],
        "scheme": tree.svg(scheme) if scheme else "", "scheme_tree": scheme,
        "company": org_link(d, ref), "total": text.plural(len(group["brands"]), ("бренд", "бренда", "брендов")),
        "fresh_total": text.plural(len(fresh), BRANDS), "off_shelf": [brand_link(d, b) for b in off_shelf],
        "by_category": [{"category": {"name": d.categories[c]["name"], "url": d.category_url(c)},
                         "brands": [brand_link(d, b) for b in _by_name(d, group["by_category"][c])]}
                        for c in categories],
        "tree": _tree(d, ref, {ref}),
        "jsonld": [], "indexable": ref in d.strong, "lastmod": d.checked.get(ref, d.built),
    }


def _row_brands(d: Data, category_id: str, brands: list[tuple[str, float]], facet: str) -> dict:
    """Марки строки ниши: первые NICHE_BRANDS и ссылка на остальные — режим изучения с фильтром ниши и владельца."""
    rest = len(brands) - NICHE_BRANDS
    return {"brands": [brand_link(d, b, category_id) for b, _ in brands[:NICHE_BRANDS]],
            "more": {"count": rest, "url": f"/explore/#cat={category_id}&{facet}"} if rest > 0 else None}


def _row_split(d: Data, row: dict) -> str:
    """Подпись строки владельца: какая часть его товаров получена условным делением марки между группами."""
    shared = sum(n for b, n in row["brands"] if b in market.split_brands(d))
    return f"из них {text.number(shared)} — условно" if shared else ""


def _short(d: Data, table: list[dict], lost: dict) -> dict:
    """Короткий рейтинг раздела: первые SHORT_ROWS владельцев, остальные одной строкой и часть без владельца — она
    видна и при нуле: ноль здесь — «у всех товаров владелец установлен», а не «данных нет»."""
    head, rest = table[:SHORT_ROWS], table[SHORT_ROWS:]
    return {"rows": [{"name": d.name(r["ref"]), "url": d.group_url(r["ref"]), "items": text.amount(r["items"], ITEMS),
                      "share": text.share(r["share"])} for r in head],
            "rest": {"label": f"Остальные {text.plural(len(rest), OWNERS)}",
                     "items": text.amount(sum(r["items"] for r in rest), ITEMS),
                     "share": text.share(sum(r["share"] for r in rest))} if rest else None,
            "unknown": {"items": text.amount(lost["items"], ITEMS), "share": text.share(lost["share"])}}


def _split_note(d: Data, category_id: str) -> str:
    """Пояснение условного деления под долями категории; марок с несколькими группами нет — пусто."""
    sp = market.split(d, category_id)
    if not sp["items"]:
        return ""
    whole = text.plural(round(market.whole(d, category_id)), ("товара", "товаров", "товаров"))
    return (f"Из {whole} {text.amount(sp['items'], ITEMS)} — у {text.plural(sp['brands'], ('марки', 'марок', 'марок'))} "
            f"с несколькими верхними группами: такие товары поделены между группами поровну. Это условность расчёта, "
            f"а не доля прав, поставок или продаж.")


def _single_view(d: Data, category_id: str) -> dict | None:
    """Вид «без условного деления» — только марки с одной установленной группой, со своим знаменателем."""
    view = market.single(d, category_id)
    if not view["split_items"]:
        return None
    left = [f"{text.amount(view['split_items'], ITEMS)} марок с несколькими группами"]
    if view["unknown_items"]:
        left.append(f"{text.amount(view['unknown_items'], ITEMS)} марок без установленной группы")
    return {"total": text.amount(view["total"], ITEMS), "left_out": " и ".join(left),
            "rows": [{"name": d.name(r["ref"]), "url": d.group_url(r["ref"]), "items": text.amount(r["items"], ITEMS),
                      "share": text.share(r["share"])} for r in view["rows"]]}


def _rank_sensitivity(d: Data, table: list[dict], lost: dict, category_id: str) -> dict | None:
    if len(table) < 2 or not lost["items"]:
        return None
    leader = table[0]
    runner_up = table[1]
    gap = leader["items"] - runner_up["items"]
    if abs(gap) < 1e-8:
        result = "Сейчас группы делят первое место. Дополнительные товары могут изменить их порядок."
    elif abs(gap - lost["items"]) < 1e-8:
        result = "При таком распределении первое место может стать общим."
    elif lost["items"] > gap:
        result = "При таком распределении другая группа может выйти на первое место."
    else:
        result = "Даже при таком распределении лидер сохраняет первое место."
    return {"leader": d.name(leader["ref"]), "items": text.number(leader["items"]), "gap": text.number(gap),
            "unknown": text.number(lost["items"]), "split": text.number(market.split(d, category_id)["items"]),
            "date": text.ru_date(d.meta.get("shelf_date")), "result": result}


def sample_view(d: Data, category_id: str) -> dict:
    """Блок «Выборка» ниши: магазины последнего обхода, даты наблюдения полки и проверки цепочек — раздельно, свежие
    товары и доля тех, у кого группа установлена, предупреждения о неполном обходе и о смене состава выборки."""
    cov = d.categories[category_id]["coverage"]
    ids = market.category_ids(d, category_id)
    checked = sorted(b["as_of"] for b in d.brands.values() if b["as_of"] and any(b["shelf"].get(c) for c in ids))
    chains = ""
    if checked:
        first, last = text.ru_date(checked[0]), text.ru_date(checked[-1])
        chains = first if first == last else f"с {first} по {last}"
    shift, shift_text = market.sample_shift(cov), ""
    if shift is not None and abs(shift) > market.SAMPLE_SHIFT:
        sign = "+" if shift > 0 else "−"
        shift_text = (f"В последнем обходе в списках магазинов {text.plural(cov['listed'], ITEMS)} против "
                      f"{cov['listed_prev_full']} в прошлом полном обходе ({sign}{abs(round(100 * shift))}%): состав "
                      f"выборки изменился, и доли могут сдвинуться не из-за ассортимента.")
    return {"has_crawl": bool(cov["crawled_at"]),
            "shops": [{"name": s["name"] or f"магазин {s['code']}", "incomplete": not s["complete"]}
                      for s in cov["shops"]],
            "attempt": text.ru_date(cov["crawled_at"]),
            "observed": text.ru_date(d.meta["shelf_date"]), "full": text.ru_date(cov["full_at"]),
            "items": text.plural(cov["fresh_items"], ITEMS),
            "owned": text.share(market.pct(cov["owned_items"], cov["fresh_items"])),
            "partial": cov["partial"], "shift": shift_text, "chains": chains}


def category_page(d: Data, category_id: str, base: str) -> dict:
    cat = d.categories[category_id]
    ids = market.category_ids(d, category_id)
    brands = [b for b in d.brands.values() if set(b["categories"]) & ids]
    section = any(c["parent"] == category_id for c in d.categories.values())  # раздел: у категории есть ниши
    table, lost = market.rows(d, category_id), market.unknown(d, category_id)
    lead = max(table[0]["share"] if table else 0.0, lost["share"])  # самая длинная полоса — на всю дорожку
    shelf = None
    if market.whole(d, category_id):
        owners_label = text.plural(len(table), OWNERS).split(" ", 1)[1]
        shelf = {
            "stats": [{"value": text.share(table[0]["share"]) if table else "—",
                       "label": ("поровну у лидеров" if len(table) > 1 and table[0]["items"] == table[1]["items"]
                                 else f"у лидера — {d.name(table[0]['ref'])}" if table else "у лидера")},
                      {"value": text.share(sum(r["share"] for r in table[:3])),
                       "label": TOP_OWNERS.get(len(table), "у трёх крупнейших владельцев")},
                      {"value": str(len(table)), "label": f"{owners_label} {'в разделе' if section else 'в нише'}"},
                      {"value": text.share(lost["share"]), "label": "владелец не установлен"}],
            "rows": [{"name": d.name(r["ref"]), "url": d.group_url(r["ref"]),
                      **_row_brands(d, category_id, r["brands"], f"owner={d.orgs[r['ref']]['slug']}&shelf=fresh"),
                      "share": text.share(r["share"]), "bar": round(market.pct(r["share"], lead), 1),
                      "ties": _ties(d, r["ref"], r["items"], category_id),
                      "items": text.amount(r["items"], ITEMS), "split": _row_split(d, r)} for r in table],
            # бренд без владельца — бренд без цепочки: в режиме изучения это уровень «нет»
            "unknown": {**_row_brands(d, category_id, lost["brands"], "shelf=unknown"), "share": text.share(lost["share"]),
                        "bar": round(market.pct(lost["share"], lead), 1)} if lost["items"] else None,
            # знаменатель долей: все товары категории, включая марки без владельца
            "total": text.plural(round(market.whole(d, category_id)), ITEMS),
            "scope": "в разделе" if section else "в нише",
            "short": _short(d, table, lost) if section else None,
            "split": _split_note(d, category_id) or None, "single": _single_view(d, category_id),
            "sample": sample_view(d, category_id), "sensitivity": _rank_sensitivity(d, table, lost, category_id)}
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
    share = None
    if shelf:
        url = base + d.category_url(category_id)
        parts = [f"{d.name(r['ref'])} — {text.share(r['share'])}" for r in table[:3]]
        if table[3:]:
            parts.append(f"остальные владельцы — {text.share(sum(r['share'] for r in table[3:]))}")
        if lost["items"]:
            parts.append(f"владелец не установлен — {text.share(lost['share'])}")
        whole = text.plural(round(market.whole(d, category_id)), ITEMS_GEN)
        warning = (f"Обход {shelf['sample']['attempt']} неполный. Доли могут быть неточными.\n"
                   if shelf["sample"]["partial"] else "")
        share = {"url": url, "text": f"{cat['name']}: {'; '.join(parts)}.\n"
                                     f"Доля полки — от {whole} в каталоге «Магнита», не продажи; "
                                     f"наблюдение полки {shelf['sample']['observed']}.\n"
                                     f"{warning}Подробнее {FRESH}: {url}"}
    return {
        "share": share,
        "path": d.category_url(category_id), "title": f"{cat['name']}: кому принадлежат бренды", "category": cat,
        "description": f"{cat['name']}: группы-владельцы и их бренды.",
        "parent": ({"name": d.categories[cat["parent"]]["name"], "url": d.category_url(cat["parent"])}
                   if cat["parent"] in d.categories else None),
        "children": [{"name": c["name"], "url": d.category_url(c["id"])}
                     for c in d.categories.values() if c["parent"] == category_id],
        "groups": [{"group": {"name": d.name(top), "url": d.group_url(top)}, "count": len(ids_),
                    "brands": [brand_link(d, b, category_id) for b in ids_]} for top, ids_ in rows],
        "unknown": [brand_link(d, b, category_id) for b in _by_name(d, unknown)],
        "concentration": concentration,
        "market": shelf, "matrix": matrix_view(d, category_id) if section else None,
        "niches": [niche_tile(d, n) for n in market.niches_of(d, category_id)] if section else [],
        "jsonld": [], "indexable": True, "lastmod": d.built,
    }


ROWS = ("строка", "строки", "строк")


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} Б"
    return f"{text.number(n / 1024)} КБ" if n < 1024 * 1024 else f"{text.number(n / 1024 / 1024)} МБ"


def data_view(manifest: dict) -> dict:
    """Паспорт датасета для страницы /data/ — из dataset/manifest.json выгрузки."""
    span = manifest["chains_checked"]
    first, last = text.ru_date(span["from"]), text.ru_date(span["to"])
    return {"schema": manifest["schema"], "build": manifest["build_id"], "date": text.ru_date(manifest["data_date"]),
            "id": manifest.get("dataset_id"), "quality": manifest["quality"],
            "ends": {text.END_LABELS[k]: n for k, n in manifest["quality"]["ends"].items()},
            "shelf": text.ru_date(manifest["shelf_date"]),
            "chains": "" if not first else first if first == last else f"с {first} по {last}",
            "files": [{"name": f["name"], "size": _size(f["bytes"]), "sha256": f["sha256"],
                       "rows": text.plural(f["rows"], ROWS) if f["rows"] is not None else ""}
                      for f in manifest["files"]],
            "rules": manifest["rules"], "compatible": manifest["compatibility"]["compatible"],
            "breaking": manifest["compatibility"]["breaking"]}


def _chain_length(brand: dict) -> int:
    return max((len(c["steps"]) for c in brand["chains"]
                if all(s["level"] != "unconfirmed" for s in c["steps"])), default=0)


def describe_change(d: Data, change: dict) -> dict:
    """Изменение человеческим языком и ссылка на страницу, к которой оно относится."""
    def label(ref: str) -> str:
        return f"«{d.name(ref)}»" if ref.startswith("brand:") else change.get("names", {}).get(ref, d.name(ref))

    if change["kind"] == "top":
        brand = f"«{d.name('brand:' + change['brand'])}»"
        names = change.get("names", {})
        before = ", ".join(names.get(r, d.name(r)) for r in change["before"])
        after = ", ".join(names.get(r, d.name(r)) for r in change["after"])
        basis = change_basis(change)
        line = f"{brand} · {basis} — {after or 'больше не установлена'}"
        if before:
            line += f" (до этого — {before})"
        if "manufacturer" in (change.get("before_basis"), change.get("after_basis")):
            line += ". Сведений о переходе прав нет."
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


def _catalog(d: Data) -> list[dict]:
    """Разделы и их ниши в порядке конфига: число брендов и товаров на полке (без товаров — пустая строка). Раздел или
    ниша без брендов не выводится: в конфиге они есть до первого обхода каталога."""
    def entry(c: dict) -> dict:
        ids = market.category_ids(d, c["id"])
        count, items = sum(1 for b in d.brands.values() if set(b["categories"]) & ids), round(market.whole(d, c["id"]))
        fresh = sum(1 for b in d.brands.values() if ids.intersection(b["shelf"]))
        label = text.plural(fresh, BRANDS) + (f" на полке, ещё {count - fresh} в справочнике" if fresh < count else "")
        return {"name": c["name"], "url": d.category_url(c["id"]), "count": count,
                "brands": label, "items": text.plural(items, ITEMS) if items else ""}

    out = []
    for c in d.categories.values():
        section = entry(c) if not c["parent"] else None
        if section and section["count"]:
            children = (entry(s) for s in d.categories.values() if s["parent"] == c["id"])
            out.append({**section, "children": [s for s in children if s["count"]]})
    return out


def _sections(d: Data) -> list[dict]:
    """Матрицы «кто где преобладает» разделов с товарами."""
    out = []
    for c in d.categories.values():
        if not c["parent"]:
            mx = matrix_view(d, c["id"])
            if mx:
                out.append({"id": c["id"], "name": c["name"], "url": d.category_url(c["id"]), "matrix": mx})
    return out


def shelf_page(d: Data, base: str) -> dict:
    """Полка: каталог разделов и ниш со ссылками на их страницы и матрицы всех разделов (прежде — на главной)."""
    has_items = bool(market.market(d).total)
    return {"path": "/shelf/", "title": "Полка: ниши и кто где преобладает" if has_items else "Разделы и ниши",
            "description": "Разделы и ниши каталога «Магнита» и крупнейшие владельцы в каждой нише по доле полки.",
            "market": has_items, "catalog": _catalog(d), "sections": _sections(d),
            "jsonld": [], "indexable": True, "lastmod": d.built}


def open_chain(chain: dict) -> bool:
    ends = [s["ref"] for s in chain["steps"] if s["kind"] == "end"]
    return bool(chain.get("conflict") or chain.get("stop_reason") or
                any(e in resolve.FILLABLE for e in ends) or (not ends and not chain["joint"]))


def incomplete(brand: dict) -> bool:
    return any(open_chain(c) for c in brand["chains"])


def home_page(d: Data, base: str) -> dict:
    # примеры под поиском: марки с цепочкой не короче двух звеньев, сначала те, у кого больше товаров на полке
    examples = sorted((b for b in d.brands.values() if _chain_length(b) >= 2),
                      key=lambda b: (-sum(b["shelf"].values()), -_chain_length(b), b["name"].casefold(), b["id"]))[:5]

    roots = [c for c in d.categories.values() if not c["parent"]]
    cards = [owner_card(d, ref) for ref in market.ranking(d)]
    # магазины последнего обхода (categories[].coverage); выгрузка без итогов обхода — без числа
    shops = {s["code"] for c in d.categories.values() for s in (c.get("coverage") or {}).get("shops", [])}
    collections = [("top", "Крупнейшие по полке", cards),
                   ("foreign", "Международные группы", [c for c in cards if c["foreign"]]),
                   ("ru", "Российские компании", [c for c in cards if not c["foreign"]]),
                   ("private", "Марки сетей", [c for c in cards if c["private"]])]
    fresh = [b for b in d.brands.values() if b["shelf"]]
    basis = Counter(b["chains"][0]["start"] if b["chains"] else "none" for b in fresh)
    return {
        "coverage": [{"name": label, "url": f"/explore/#shelf=fresh&basis={key}", "count": basis[key]}
                     for key, label in (("trademark", "По товарному знаку"), ("manufacturer", "По этикетке"),
                                        ("none", "Без цепочки"))],
        "unfinished": sum(map(incomplete, fresh)),
        "market": bool(market.market(d).total),
        "shelf": {"shops": text.plural(len(shops), ("магазине", "магазинах", "магазинах")) if shops else "",
                  "date": text.ru_date(d.meta.get("shelf_date") or d.built)},
        "stats": [_stat(sum(1 for b in d.brands.values() if any(b["shelf"].values())),
                        ("бренд на полке", "бренда на полке", "брендов на полке")),
                  _stat(len(d.groups), OWNERS),
                  _stat(len(d.orgs), ("компания в справочнике", "компании в справочнике", "компаний в справочнике")),
                  _stat(round(market.market(d).total), ITEMS_IN_CATALOG)],
        "sections": _sections(d),
        "collections": [{"id": key, "name": name, "cards": found[:6]} for key, name, found in collections if found],
        "niche_groups": [{"section": {"name": c["name"], "url": d.category_url(c["id"])},
                          "niches": [niche_tile(d, n) for n in market.niches_of(d, c["id"])]}
                         for c in roots if market.niches_of(d, c["id"])],
        "path": "/", "title": "Кому принадлежат бренды с полок магазинов",  # « — Кто владеет» добавляет base.html
        "description": "Цепочки владения брендами по каталогу «Магнита»: от бренда до верхнего владельца, "
                       "с источником и датой у каждого звена.",
        "examples": [{**brand_link(d, b["id"]), "owners": ", ".join(d.name(t) for t in b["tops"])} for b in examples],
        "categories": _catalog(d),
        "recent": [describe_change(d, c) for c in d.changes[:10]],
        "jsonld": [{"@context": "https://schema.org", "@type": "WebSite", "name": "Кто владеет", "url": base + "/"}],
        "indexable": True, "lastmod": d.built,
    }


def companies_page(d: Data, base: str) -> dict:
    """Все владельцы по убыванию доли всей полки; владельцы без товаров — следом, по числу брендов."""
    ranked = market.ranking(d)
    rows = [owner_card(d, ref) for ref in market.all_owners(d)]
    return {"path": "/companies/", "title": "Компании: у кого сколько полки" if ranked else "Компании",
            "description": "Владельцы брендов с полок магазинов по доле полки: сколько товаров стоит за каждой группой.",
            "rows": rows, "market": bool(ranked), "total_label": text.plural(len(rows), OWNERS),
            "jsonld": [], "indexable": True, "lastmod": d.built}


def scan_page(d: Data, base: str) -> dict:
    """Сканер штрихкода: статическая оболочка — марку по коду спрашивает static/scan.js из браузера посетителя."""
    return {"path": "/scan/", "title": "Сканер штрихкода",
            "description": "Наведите камеру на штрихкод товара и узнайте, кому принадлежит бренд.",
            "brands_label": text.plural(len(d.brands), BRANDS), "jsonld": [], "indexable": True, "lastmod": d.built}


def map_page(d: Data, base: str) -> dict:
    """Карта владельцев: все группы деревьями на одном листе, бренды без владельца — отдельным полем."""
    sheet = ownermap.sheet(d)
    entries = ownermap.index(sheet)
    groups = {o["slug"]: o for o in d.orgs.values()}
    for entry in entries:
        if entry["t"] == "g":
            org = groups[entry["k"]]
            labels = [entry["n"], org["name"], org.get("name_en")]
        else:
            brand = d.brands[entry["k"]]
            labels = [brand["name"], brand.get("original_name") or brand["name"], *brand["aliases"]]
        entry["aliases"] = list(dict.fromkeys(v for label in labels if label for v in text.search_variants(label)))
    fresh = sum(1 for b in d.brands.values() if b["shelf"])
    counts = f"{text.plural(len(sheet['trees']), OWNERS)} и {text.plural(len(d.brands), BRANDS)} в справочнике"
    counts += f", на полке — {text.plural(fresh, BRANDS)}"
    if sheet["lost"]:
        lost = text.plural(len(sheet["lost"]), ("бренда", "брендов", "брендов"))
        counts += f"; у {lost} владелец не установлен"
    return {"path": "/map/", "title": "Карта владельцев",
            "description": "Все владельцы брендов с полки на одной карте: от владельца через его компании — к маркам.",
            "counts": counts, "map": ownermap.svg(sheet), "shares": sheet["shares"], "missing": sheet["missing"],
            "index": entries, "groups": ownermap.group_rows(sheet),
            "jsonld": [], "indexable": True, "lastmod": d.built}
