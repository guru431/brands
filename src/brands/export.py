"""Выгрузка последней принятой сборки: JSON для сайта (план 2) и открытый датасет под CC BY 4.0."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from itertools import islice
from pathlib import Path

from brands import clock, owner_pages, resolve, store
from brands.display import org_display
from brands.fsutil import staging
from brands.norm import is_generic, norm_name, translit
from brands.persons import find_leaks, mask_person_inns
from brands.site.text import END_LABELS, LEVELS
from brands.sources import fsa, rospatent

INDEX_LEVELS = {"registry", "company_report"}
# Версия контракта выгрузки: 2 — orgs[].top, edges[].rechecked_at (план 2б); 3 — meta.data_date, meta.stale_days;
# 4 — brands[].shelf, orgs[].display (сайт 3); 5 — orgs[].retailer, meta.shelf_fresh_days; 6 — categories[].coverage
# (охват и свежесть полки по итогам обхода), meta.shelf_date, meta.data_build, dataset/manifest.json. Сайт собирается
# только на своей версии.
# 9 — основание и названия в истории, конфликты контроля, косвенные сверки и ниши источников.
# 10 — сводка качества, косвенные основания и суммарный контроль.
CONTRACT = 10
# Версия схемы открытого датасета (dataset/*.csv, паспорт — dataset/manifest.json). Своя, а не CONTRACT: контракт
# растёт с каждым полем JSON для сайта, а читателю CSV новый номер нужен только при ломающей правке колонок — удалении,
# переименовании, смене порядка или смысла. Новая колонка в конце и новое объявленное значение номер не меняют.
DATASET_SCHEMA = 1
# Окно свежей полки для долей (решение владельца 2026-10-12) — общее со сборкой: resolve.shelf_cutoff.
SHELF_FRESH_DAYS = resolve.SHELF_FRESH_DAYS
JSON_FILES =("meta", "brands", "orgs", "groups", "categories", "trademarks", "edges", "sources", "changes")
ATTRIBUTION = [
    "Реестр товарных знаков: Роспатент, открытые данные (CC BY 3.0), https://rospatent.gov.ru/opendata/7730176088-tz",
    "Сведения ЕГРЮЛ: ФНС России, выписки https://egrul.nalog.ru",
    "Материнские компании иностранных юрлиц: GLEIF (CC0), https://www.gleif.org",
    "Сверка изготовителей: реестр деклараций Росаккредитации, https://fsa.gov.ru/opendata/7736638268-rds/",
    "Наличие на полке: открытый каталог «Магнита», https://magnit.ru",
]
LICENSE_TEXT = (
    "Датасет «Кто владеет» (ktovladeet.ru) распространяется по лицензии Creative Commons Attribution 4.0 "
    "International (CC BY 4.0): https://creativecommons.org/licenses/by/4.0/\n"
    "При использовании укажите источник: «Кто владеет», ktovladeet.ru.\n\nИсточники данных:\n"
)


CHANGES_SQL = ("SELECT c.build_id AS build, substr(b.created_at, 1, 10) AS date, c.entity, c.change, c.before, "
               "c.after FROM change_log c JOIN build b ON b.id = c.build_id AND b.status = 'ok' "
               "WHERE c.build_id <= ? ")
RECHECKED_SQL = ("SELECT c.subject, c.relation, c.object, c.source_id, c.share_exact, k.checked_at FROM claim_check k "
                 "JOIN claim c ON c.id = k.claim_id JOIN source s ON s.id = c.source_id "
                 "WHERE k.result = 'confirmed' AND k.checked_at >= s.retrieved_at AND "
                 "k.id = (SELECT MAX(last.id) FROM claim_check last WHERE last.claim_id = c.id "
                 "AND last.result IN ('confirmed', 'refuted'))")
# Сборка и дата данных — последняя принятая сборка с изменениями, а без изменений — первая принятая: ночная сборка на тех же
# данных её не сдвигает, и сайт собирается в те же байты. Наблюдение полки новее этой сборки сдвигает дату к себе
# (collect): товары читаются из живой shelf_item, и обход меняет доли без записи в журнале изменений.
DATA_BUILD_SQL = ("SELECT id, substr(created_at, 1, 10) FROM build WHERE id = COALESCE("
                  "(SELECT MAX(c.build_id) FROM change_log c JOIN build b ON b.id = c.build_id AND b.status = 'ok' "
                  "WHERE c.build_id <= ?), (SELECT MIN(id) FROM build WHERE status = 'ok'))")


def _edge_state(raw: str | None) -> dict | None:
    """Состояние связи из журнала: голая строка уровня (связь добавлена или снята) или JSON [уровень, доля]."""
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return {"level": raw, "share": None}
    if isinstance(value, list):
        return {"level": value[0], "share": value[1]}
    return {"level": str(value), "share": None}


def _change(row) -> dict:
    """Запись журнала в едином виде: связь (edge) или верхний владелец бренда (top)."""
    out = {"build": row["build"], "date": row["date"], "change": row["change"]}
    entity = row["entity"]
    if entity.startswith("edge:"):
        subject, relation, obj = entity[5:].split("|", 2)
        out.update(kind="edge", subject=subject, relation=relation, object=obj,
                   before=_edge_state(row["before"]), after=_edge_state(row["after"]))
    else:  # top:brand:<id>
        out.update(kind="top", brand=entity.split(":", 2)[2],
                   before=json.loads(row["before"] or "[]"), after=json.loads(row["after"] or "[]"))
    return out


def _slug_part(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", translit(norm_name(s))).strip("-")


def org_slug(ref: str) -> str:
    """Адрес страницы юрлица: org:ru:<ИНН> → ИНН; иностранное — <страна>-<рег. номер или название>; LEI — lei-<код>."""
    kind, _, rest = ref.removeprefix("org:").partition(":")
    if kind == "ru":
        return rest
    if kind == "lei":
        return f"lei-{_slug_part(rest)}"
    country, _, ident = rest.partition(":")
    return f"{_slug_part(country)}-{_slug_part(ident)}".strip("-")


def org_slugs(refs: Iterable[str]) -> dict[str, str]:
    """Slug для каждого юрлица; совпавшие slug получают суффикс из хеша id — так адрес не зависит от порядка."""
    by_slug: dict[str, list[str]] = defaultdict(list)
    for ref in refs:
        by_slug[org_slug(ref)].append(ref)
    return {ref: slug if len(same) == 1 else f"{slug}-{hashlib.sha1(ref.encode()).hexdigest()[:6]}"
            for slug, same in by_slug.items() for ref in same}


def _tm_status(row) -> str | None:
    if row is None:
        return None
    return "active" if rospatent.is_current(row["actual"], row["expiry_date"]) else "expired"


def _step(kind: str, e: resolve.Edge, used: set[int], ref: str | None = None) -> dict:
    used.update(e.source_ids)
    return {"kind": kind, "ref": ref or e.object, "share": e.share_exact, "level": e.level,
            "sources": list(e.source_ids), "since": e.valid_from, "checked_at": e.checked_at}


def _chain(by_subject, brand_ref: str, start_kind: str, start: str, settings, used: set[int],
           controlled: frozenset[tuple[str, str]], combined: dict) -> dict:
    steps = []
    own = by_subject.get(brand_ref, [])
    if start_kind == "trademark":
        for tm in (e for e in own if e.relation == "uses_trademark" and e.level != "unconfirmed"):
            holder = next((h for h in by_subject.get(tm.object, [])
                           if h.relation == "holder" and h.object == start), None)
            if holder:
                steps += [_step("trademark", tm, used), _step("holder", holder, used)]
                break
    elif start_kind == "manufacturer":
        maker = next(e for e in own if e.relation == "manufacturer" and e.object == start)
        steps.append(_step("manufacturer", maker, used))
    path, stop_reason = resolve.ownership_path(by_subject, start, controlled, combined)
    for a, b in zip(path, path[1:]):
        if combined.get(a) == b:
            _, links = resolve.combined_control(by_subject, a, controlled)
            sources = sorted({sid for link in links for sid in link.source_ids})
            used.update(sources)
            steps.append({"kind": "owner", "ref": b, "share": None, "since": None, "sources": sources,
                          "level": min((e.level for e in links), key=resolve.LEVEL_RANK.get),
                          "checked_at": min(e.checked_at for e in links),
                          "combined": [{"ref": e.object, "share": e.share_exact} for e in links if e.subject == a]})
        else:
            edge = next(x for x in by_subject[a] if x.relation == "owner" and x.object == b)
            steps.append(_step("owner", edge, used))
    top = path[-1]
    steps += [_step("end", e, used) for e in by_subject.get(top, []) if e.relation == "chain_end"]
    owners_of_top = [e for e in by_subject.get(top, []) if e.relation == "owner" and e.level != "unconfirmed"]
    as_of = min(s["checked_at"] for s in steps)[:10] if steps else None
    for step in steps:
        step["stale"] = (clock.today() - dt.date.fromisoformat(step["checked_at"][:10])).days > settings.stale_days
    stale = any(s["stale"] for s in steps)
    return {"start": start_kind, "start_ref": start, "top": top if stop_reason is None else None,
            "stop_reason": stop_reason, "conflict": resolve.control_conflict(by_subject, top, controlled),
            "joint": (stop_reason is None and resolve.controlling(by_subject, top, controlled, combined) is None and len(owners_of_top) >= 2
                      and not resolve.control_conflict(by_subject, top, controlled)),
            "steps": steps, "as_of": as_of, "stale": stale}


def _crawl_runs(con: sqlite3.Connection) -> dict[str, list[sqlite3.Row]]:
    """Итоги обхода полки (shelf_crawl): начало прогона → строки магазинов."""
    runs: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in con.execute("SELECT run_at, shop, path, category_id, products, complete FROM shelf_crawl ORDER BY id"):
        runs[r["run_at"]].append(r)
    return runs


def _coverage(ids: set[str], crawls, brands: list[dict], settings) -> dict:
    """Охват полки категории (ниши или раздела с его нишами) для блока «Выборка» сайта. Прогон полный, когда дочитаны
    все настроенные пары магазина и раздела каталога; listed — товаров в списках за прогон (товар в двух магазинах —
    дважды): им сравнивается состав выборки. fresh_items и owned_items — свежие товары, как у долей, и те из них, у
    чьего бренда установлена группа. Итогов обхода нет (база до них) — поля обхода пусты."""
    paths = {path for path, category in settings.magnit_categories.items() if category in ids}
    expected = {(shop, path) for shop in settings.magnit_shops for path in paths}
    last = None
    latest_rows: list[sqlite3.Row] = []
    incomplete: set[str] = set()
    full: list[str] = []
    listed_by_run: dict[str, int] = {}
    for run_at, rows in sorted(crawls.items()):
        relevant = [row for row in rows if row["category_id"] in ids]
        if not relevant and not expected:
            continue
        last, latest_rows = run_at, relevant
        seen = {(row["shop"], row["path"]) for row in relevant}
        incomplete = {shop for shop, _ in expected - seen}
        incomplete.update(row["shop"] for row in relevant if not row["complete"])
        if not incomplete:
            full.append(run_at)
        if relevant:
            listed_by_run[run_at] = sum(row["products"] for row in relevant)
    shops = {row["shop"] for row in latest_rows} | incomplete
    place = {s: i for i, s in enumerate(settings.magnit_shops)}
    prev = full[:-1] if full and full[-1] == last else full
    items = [(n, bool(b["tops"])) for b in brands for c, n in b["shelf"].items() if c in ids]
    return {"crawled_at": last[:10] if last else None,
            "shops": [{"code": s, "name": settings.magnit_shop_names.get(s), "complete": s not in incomplete}
                      for s in sorted(shops, key=lambda s: (place.get(s, len(place)), s))],
            "partial": bool(incomplete),
            "full_at": full[-1][:10] if full else None,
            "listed": listed_by_run.get(last) if last else None,
            "listed_prev_full": listed_by_run[prev[-1]] if prev else None,
            "fresh_items": sum(n for n, _ in items), "owned_items": sum(n for n, owned in items if owned)}


def collect(con: sqlite3.Connection, settings, build_id: int) -> dict:
    edges = resolve.load_build_edges(con, build_id)
    by_subject = resolve.index(edges)
    by_object: dict[str, list[resolve.Edge]] = defaultdict(list)
    for e in edges:
        by_object[e.object].append(e)
    tops = resolve.load_build_tops(con, build_id)
    build = con.execute("SELECT created_at, stats FROM build WHERE id = ?", (build_id,)).fetchone()
    snapshot = json.loads(build["stats"])
    combined = snapshot.get("combined_control", {})
    combined_children = defaultdict(set)
    for child, parent in combined.items():
        combined_children[parent].add(child)
    controlled = (frozenset(map(tuple, snapshot["consolidated"])) if "consolidated" in snapshot else
                  resolve.consolidated(con, edges, owner_pages.load(settings.owner_pages_path)))
    used: set[int] = set()  # источники звеньев цепочек (_chain); итог — по выгружаемым связям после списка брендов
    history: dict[str, list[dict]] = defaultdict(list)
    previous = {row[0]: row[1] for row in con.execute(
        "SELECT id, lag(id) OVER (ORDER BY id) FROM build WHERE status = 'ok'")}
    names = {f"org:{i}": org_display(name, i, settings.display_names) for i, name in con.execute("SELECT id, name FROM org")}

    def change(row):
        c = _change(row)
        if c["kind"] == "top":
            for side, version in (("before", previous[c["build"]]), ("after", c["build"])):
                start = con.execute("SELECT start_kind FROM top_owner WHERE build_id = ? AND brand_id = ?",
                                    (version, c["brand"])).fetchone()
                c[side + "_basis"] = start[0] if start else "none"
            refs = c["before"] + c["after"]
        else:
            refs = [c["subject"], c["object"]]
        c["names"] = {ref: names[ref] for ref in refs if ref in names}
        return c

    for r in con.execute(CHANGES_SQL + "AND c.entity LIKE 'top:brand:%' ORDER BY c.id", (build_id,)):
        c = change(r)
        history[c["brand"]].append(c)
    retailer_of = {f"org:ru:{inn}": key for key, inns in settings.retailer_inns.items() for inn in inns}
    shelf: dict[str, dict[str, int]] = defaultdict(dict)  # бренд → категория → товаров на полке
    latest = con.execute("SELECT MAX(observed_at) FROM shelf_item").fetchone()[0]
    for brand_id, category_id, n in con.execute(
            "SELECT brand_id, category_id, COUNT(*) FROM shelf_item WHERE observed_at >= ? GROUP BY 1, 2 "
            "ORDER BY 1, 2", (resolve.shelf_cutoff(con),)):
        if category_id in settings.categories:
            shelf[brand_id][category_id] = n

    brands = []
    for row in con.execute("SELECT * FROM brand ORDER BY id"):
        ref = f"brand:{row['id']}"
        if ref not in tops or is_generic(row["name"], settings.generic_brand_names):
            continue  # псевдобренд, созданный до того, как его слова попали в конфиг, не публикуется
        start_kind, top_refs = tops[ref]
        own = by_subject.get(ref, [])
        chains = [_chain(by_subject, ref, start_kind, s, settings, used, controlled, combined)
                  for s in resolve.brand_starts(by_subject, ref)[1]]
        levels = {s["level"] for c in chains for s in c["steps"]}
        levels |= {e.level for e in own if e.relation == "manufacturer"}
        holders = {h.object for tm in own if tm.relation == "uses_trademark" and tm.level != "unconfirmed"
                   for h in by_subject.get(tm.object, []) if h.relation == "holder"}
        makers = {e.object for e in own if e.relation == "manufacturer"}
        private_label_of = sorted({retailer_of[r] for r in holders | makers if r in retailer_of})
        brands.append({
            "id": row["id"], "name": row["name"], "kind": "private_label" if private_label_of else "maker",
            "private_label_of": private_label_of,
            # ключ тёзки ([brand_namesakes]) — «ключ@раздел»: наружу идёт ключ названия, у тёзок он общий
            "aliases": sorted({a[0].split("@", 1)[0] for a in con.execute(
                "SELECT alias_norm FROM brand_alias WHERE brand_id = ?", (row["id"],))}),
            # ниши бренда — те, где стоят его свежие товары: по ним же считаются доли. brand_category помнит все
            # ниши, где бренд когда-либо видели, — она в ход идёт, только когда свежих товаров у бренда нет вовсе
            "categories": sorted(shelf[row["id"]]) if row["id"] in shelf else [c[0] for c in con.execute(
                "SELECT category_id FROM brand_category WHERE brand_id = ? ORDER BY 1", (row["id"],)) if c[0] in settings.categories],
            "retailers": sorted({e.object.split(":", 1)[1] for e in own if e.relation == "sold_in"}),
            "shelf": shelf.get(row["id"], {}),
            "manufacturers": sorted({e.object for e in own if e.relation == "manufacturer"}),
            "trademarks": [{"ref": e.object, "level": e.level} for e in own if e.relation == "uses_trademark"],
            "tops": top_refs, "chains": chains,
            "as_of": min((c["as_of"] for c in chains if c["as_of"]), default=None),
            "stale": any(c["stale"] for c in chains),
            "indexable": bool(levels & INDEX_LEVELS),
            "history": history.get(row["id"], []),
        })
    # связи неопубликованного бренда (псевдобренда) не выгружаются: в датасете и на сайте они ссылались бы на бренд,
    # которого нет, — проверка выгрузки (verify) остановила бы сайт
    published = {f"brand:{b['id']}" for b in brands}
    edges = [e for e in edges if not e.subject.startswith("brand:") or e.subject in published]
    used = {sid for e in edges for sid in e.source_ids}

    org_refs = sorted({r for e in edges for r in (e.subject, e.object) if r.startswith("org:")})
    slugs = org_slugs(org_refs)
    # бренды юрлица: верхний владелец или звено цепочки — один проход, а не обход всех брендов на каждое юрлицо
    brands_of: dict[str, set[str]] = defaultdict(set)
    for b in brands:
        for r in set(b["tops"]) | {x for c in b["chains"] for s in c["steps"] for x in (c["start_ref"], s["ref"])}:
            brands_of[r].add(b["id"])
    orgs = []
    checked_orgs = {r[0] for r in con.execute("SELECT org_id FROM org_card")}
    for ref in org_refs:
        row = con.execute("SELECT * FROM org WHERE id = ?", (ref[4:],)).fetchone()
        if row is None:
            continue
        own = by_subject.get(ref, [])
        path, stop_reason = resolve.ownership_path(by_subject, ref, controlled, combined)
        orgs.append({
            "id": ref, "slug": slugs[ref], "name": row["name"],
            "display": org_display(row["name"], ref[4:], settings.display_names),
            "name_en": row["name_en"], "kind": row["kind"],
            "country": row["country"], "country_raw": row["country_raw"], "inn": row["inn"], "ogrn": row["ogrn"],
            "lei": row["lei"],
            "status": "unknown" if row["kind"] == "ru" and row["status"] == "active" and ref[4:] not in checked_orgs
            else row["status"],
            "top": path[-1] if stop_reason is None else None, "path": path,
            "conflict": resolve.control_conflict(by_subject, ref, controlled),
            "retailer": retailer_of.get(ref),
            "owners": [{"ref": e.object, "share": e.share_exact, "level": e.level, "sources": list(e.source_ids),
                        "since": e.valid_from, "control": ref not in combined and resolve.controlling(by_subject, ref, controlled, combined) == e.object}
                       for e in own if e.relation == "owner"],
            "ends": [{"code": e.object[4:], "share": e.share_exact, "level": e.level, "sources": list(e.source_ids)}
                     for e in own if e.relation == "chain_end"],
            "combined_parent": combined.get(ref),
            "children": sorted(combined_children[ref] | {e.subject for e in by_object.get(ref, []) if e.relation == "owner"
                                and resolve.controlling(by_subject, e.subject, controlled, combined) == ref}),
            "participations": sorted({e.subject for e in by_object.get(ref, []) if e.relation == "owner"
                                      and e.level != "unconfirmed"
                                      and resolve.controlling(by_subject, e.subject, controlled, combined) != ref}),
            "trademarks": sorted({e.subject for e in by_object.get(ref, []) if e.relation == "holder"}),
            "brands": sorted(brands_of.get(ref, ())),
        })

    groups: dict[str, dict] = {}
    for b in brands:
        for top in b["tops"]:
            group = groups.setdefault(top, {"org": top, "brands": [], "by_category": defaultdict(list)})
            group["brands"].append(b["id"])
            for category in b["categories"]:
                group["by_category"][category].append(b["id"])

    trademarks = []
    for ref in sorted({e.object for e in edges if e.relation == "uses_trademark"}
                      | {e.subject for e in edges if e.relation == "holder"}):
        row = con.execute("SELECT reg_date, expiry_date, card_url, actual FROM tm_registry WHERE reg_no = ?",
                          (ref[3:],)).fetchone()
        trademarks.append({"id": ref, "reg_no": ref[3:],
                           "holder": next((e.object for e in by_subject.get(ref, []) if e.relation == "holder"),
                                          None),
                           "reg_date": row["reg_date"] if row else None,
                           "expiry_date": row["expiry_date"] if row else None,
                           "card_url": row["card_url"] if row else None,
                           "status": snapshot.get("mark_status", {}).get(ref, _tm_status(row))})

    published_edges = {e.key: e for e in edges}
    transfers = defaultdict(list)
    for brand, org, origin, section, number, roles, sid, archive in con.execute(
            "SELECT t.brand_id, m.org_id, t.origin, t.section, t.decl_no, t.roles, t.source_id, r.archive "
            "FROM declaration_transfer t JOIN maker_check m USING(brand_id, name_norm) "
            "LEFT JOIN declaration_release r ON r.source_id = t.source_id "
            "WHERE m.outcome = 'new_section' AND m.org_id IS NOT NULL ORDER BY t.brand_id, t.name_norm"):
        if number and len(number) <= 64 and mask_person_inns(number) == number and re.fullmatch(r"[A-ZА-ЯЁ0-9. /-]+", number):
            key = f"brand:{brand}|manufacturer|org:{org}"
            edge = published_edges.get(key)
            if not edge or edge.level == "registry":
                continue
            transfers[key].append({"origin": origin, "section": section, "number": number,
                                   "roles": json.loads(roles), "source": sid, "archive": archive})
            used.add(sid)
    niches = {sid: c for sid, c in con.execute("SELECT source_id, category_id FROM shelf_item") if c in settings.categories}
    ids = sorted(used)
    sources = [] if not ids else [
        {"id": r["id"], "url": r["url"], "kind": r["kind"], "publisher": r["publisher"],
         "published_at": r["published_at"], "retrieved_at": r["retrieved_at"], "archive_url": r["archive_url"],
         "link_status": r["link_status"], "category": niches.get(r["id"])}
        for r in con.execute(f"SELECT * FROM source WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)]

    rechecked = {}
    for s, r, o, sid, share, at in con.execute(RECHECKED_SQL):
        key = f"{s}|{r}|{o}"
        edge = published_edges.get(key)
        if edge and sid in edge.source_ids and store.same_share(share, edge.share_exact):
            rechecked[key] = max(rechecked.get(key, ""), at[:10])
    declarations = defaultdict(list)
    for subject, obj, sid, number, date, roles in con.execute(
            "WITH docs AS (SELECT 'brand:' || m.brand_id subject, 'org:' || m.org_id object, m.source_id, "
            "m.decl_no number, r.role FROM maker_check m LEFT JOIN declaration_role r ON r.brand_id = m.brand_id "
            "AND r.name_norm = m.name_norm AND r.source_id = m.source_id AND r.number = m.decl_no "
            "WHERE m.outcome IN ('confirmed', 'replaced', 'new') AND m.org_id IS NOT NULL AND m.decl_no IS NOT NULL "
            "UNION ALL SELECT c.subject, c.object, c.source_id, c.quote, NULL FROM claim c "
            "WHERE c.relation = 'manufacturer' AND NOT EXISTS (SELECT 1 FROM maker_check m "
            "WHERE 'brand:' || m.brand_id = c.subject AND 'org:' || m.org_id = c.object AND m.source_id = c.source_id)) "
            "SELECT d.subject, d.object, d.source_id, d.number, s.published_at, GROUP_CONCAT(DISTINCT d.role) "
            "FROM docs d JOIN source s ON s.id = d.source_id WHERE s.publisher = ? "
            "GROUP BY d.subject, d.object, d.source_id, d.number ORDER BY d.number, d.source_id", (fsa.PUBLISHER,)):
        key = f"{subject}|manufacturer|{obj}"
        edge = published_edges.get(key)
        if edge and sid in edge.source_ids and number and len(number) <= 64 and mask_person_inns(number) == number:
            if re.fullmatch(r"[A-ZА-ЯЁ0-9. /\-]+", number):
                declarations[key].append({"number": number, "date": date, "role": ", ".join(sorted(roles.split(",")))
                                          if roles else ""})
    data_build, data_date = con.execute(DATA_BUILD_SQL, (build_id,)).fetchone()
    report_build = data_build
    if build_id != data_build:
        earlier = {(e.subject, e.relation, e.object) for e in resolve.load_build_edges(con, data_build)}
        current = {(e.subject, e.relation, e.object) for e in resolve.load_build_edges(con, build_id)}
        if earlier != current:
            report_build = build_id
            if snapshot.get("edge_keys_sha256"):
                report_build = con.execute("SELECT MIN(id) FROM build WHERE status = 'ok' AND id BETWEEN ? AND ? "
                                           "AND json_extract(stats, '$.edge_keys_sha256') = ?",
                                           (data_build, build_id, snapshot["edge_keys_sha256"])).fetchone()[0] or build_id
    crawls = _crawl_runs(con)
    categories = []
    for c in settings.categories.values():
        ids = {c.id} | {child.id for child in settings.categories.values() if child.parent == c.id}
        categories.append({"id": c.id, "name": c.name, "parent": c.parent,
                           "brands": sum(not ids.isdisjoint(b["categories"]) for b in brands),
                           "coverage": _coverage(ids, crawls, brands, settings)})
    quality = _quality(brands, categories, transfers, edges, settings.stale_days)
    return {
        # data_build — сборка, на которой данные последний раз менялись (от неё data_date): ночная сборка без изменений
        # её не сдвигает, поэтому паспорт датасета с ней — те же байты
        "meta": {"build_id": build_id, "built_at": build["created_at"], "generated_at": clock.now_iso(),
                 "data_build": data_build, "report_build": report_build,
                 "quality": quality, "contract": CONTRACT, "data_date": max(data_date, latest[:10]) if latest else data_date,
                 "shelf_date": latest[:10] if latest else None,  # самое свежее наблюдение полки
                 "stale_days": settings.stale_days, "shelf_fresh_days": SHELF_FRESH_DAYS,
                 "license": "CC BY 4.0", "attribution": ATTRIBUTION, "retailers": settings.retailer_names,
                 "counts": {"brands": len(brands), "orgs": len(orgs), "edges": len(edges)}},
        "brands": brands, "orgs": orgs,
        "groups": [{**g, "by_category": dict(g["by_category"])} for _, g in sorted(groups.items())],
        "categories": categories,
        "trademarks": trademarks,
        "edges": [{"subject": e.subject, "relation": e.relation, "object": e.object, "share": e.share_exact,
                   "level": e.level, "valid_from": e.valid_from, "checked_at": e.checked_at,
                   "rechecked_at": rechecked.get(e.key), "sources": list(e.source_ids),
                   "declarations": declarations[e.key], "transfers": transfers[e.key]} for e in edges],
        "sources": sources,
        "changes": [change(r) for r in con.execute(CHANGES_SQL + "ORDER BY c.id DESC LIMIT 500", (build_id,))],
    }


def _quality(brands, categories, transfers, edges, stale_days):
    basis = {key: {"brands": 0, "items": 0} for key in ("trademark", "manufacturer", "new_section", "none")}
    ends = defaultdict(int)
    for brand in brands:
        kind = next((c["start"] for c in brand["chains"]), "none")
        brand["indirect"] = any(f"brand:{brand['id']}|manufacturer|{c['start_ref']}" in transfers
                                for c in brand["chains"] if c["start"] == "manufacturer")
        if brand["indirect"]:
            kind = "new_section"
        basis[kind]["brands"] += 1
        basis[kind]["items"] += sum(brand["shelf"].values())
    cutoff = (clock.today() - dt.timedelta(days=stale_days)).isoformat()
    links = [e for e in edges if e.relation != "sold_in"]
    for e in links:
        if e.relation == "chain_end":
            ends[e.object[4:]] += 1
    stale = sum(e.checked_at[:10] < cutoff for e in links)
    niches = [c["coverage"] for c in categories if c["parent"]]
    return {"basis": basis, "ends": dict(sorted(ends.items())), "links": len(links), "stale": stale,
            "stale_ratio": round(stale / len(links), 5) if links else 0,
            "stale_days": stale_days, "conflicts": sum(any(c.get("conflict") for c in b["chains"]) for b in brands),
            "niches": len(niches), "complete": sum(bool(c["crawled_at"]) and not c["partial"] for c in niches),
            "partial": sum(c["partial"] for c in niches)}


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


MANIFEST = "manifest.json"
MAX_ERRORS = 20
# Описания отношений edges.csv; коды — store.RELATIONS (тест сверяет, что описаны все).
RELATION_NOTES = {
    "uses_trademark": "бренд выпускается под товарным знаком (object — tm:<номер знака>)",
    "holder": "правообладатель товарного знака (subject — tm:<номер>, object — юрлицо)",
    "manufacturer": "производитель по этикетке товара; производитель — не владелец марки",
    "owner": "участник или акционер юрлица (share — доля, %)",
    "sold_in": "бренд продаётся в сети (object — retailer:<сеть>)",
    "chain_end": "конец цепочки владения: дальше данных нет или они не публикуются (object — end:<код>, см. end_codes)",
}
SOURCE_KIND_NOTES = {"registry": "государственный или международный реестр", "company_report": "отчёт компании",
                     "press": "статья или страница о владельцах", "retailer": "карточка товара в каталоге сети"}
DATASET_RULES = [
    "Поле chain_start показывает, начинается ли цепочка с товарного знака или с изготовителя по этикетке. "
    "Группа изготовителя указывается при отсутствии подтверждённого товарного знака и не устанавливает права на марку.",
    "Производитель — не владелец: связь manufacturer говорит, кто сделал товар по этикетке, а не кому принадлежит "
    "марка. Владение идёт по знаку (uses_trademark → holder) и по участникам юрлиц (owner) до конца цепочки.",
    "top_owner_ids — верхние владельцы бренда через «;». Если их несколько, на сайте товары бренда в доле полки "
    "делятся между ними поровну — это договорённость проекта, а не измерение.",
    "shelf.csv: каждый свежий SKU учтён один раз в основной нише; общий объём ниши — сумма товаров всех марок.",
    "Для расчёта доли группы делите товары каждой марки поровну между её top_owner_ids, затем суммируйте по группе. "
    "Марки без установленной группы входят в общий объём ниши. Это доля каталога «Магнита».",
    "Физические лица не публикуются: конец цепочки persons — доля у частных лиц, без имён и ИНН.",
    "Уровень level — сила подтверждения связи; unconfirmed — один источник, связь в цепочку не входит.",
]
COMPATIBILITY = {
    "compatible": ["новая колонка в конце файла", "новое значение перечисления, объявленное в manifest.json",
                   "новый файл датасета"],
    "breaking": ["удаление или переименование колонки", "смена порядка колонок", "смена смысла или формата значения",
                 "удаление значения перечисления"],
    "rule": "schema растёт на единицу при ломающем изменении; совместимые изменения номер не меняют",
}


def _col(name: str, description: str, *, required: bool = False, values: dict | None = None,
         many: bool = False) -> dict:
    out = {"name": name, "description": description, "required": required, "list": many}
    if values is not None:
        out["values"] = values
    return out


def dataset_columns(settings=None) -> dict[str, list[dict]]:
    """Колонки файлов датасета с описаниями; values — все допустимые значения (перечисление), list — значения
    через «;». Заголовки CSV берутся отсюда же."""
    dates = "дата ГГГГ-ММ-ДД"
    return {
        "brands.csv": [
            _col("id", "id бренда; страница — /brand/<id>/", required=True),
            _col("name", "название бренда", required=True),
            _col("kind", "вид марки", required=True,
                 values={"maker": "нет отметки СТМ", "private_label": "собственная марка сети"}),
            _col("categories", "ниши бренда на полке (id категорий сайта)", many=True),
            _col("retailers", "сети, где бренд продаётся", values=dict(sorted(settings.retailer_names.items())) if settings else {},
                 many=True),
            _col("top_owner_ids", "верхние владельцы (id из orgs.csv); пусто — владелец не установлен", many=True),
            _col("top_owner_names", "названия верхних владельцев в том же порядке", many=True),
            _col("as_of", f"самая старая проверка звеньев цепочки, {dates}; пусто — цепочки нет"),
            _col("chain_start", "начало цепочки принятой сборки",
                 values={"trademark": "товарный знак", "manufacturer": "изготовитель по этикетке", "none": "цепочки нет"}),
        ],
        "orgs.csv": [
            _col("id", "org:ru:<ИНН> — российское юрлицо; иначе иностранное (org:lei:<LEI> или "
                       "org:<вид>:<страна>:<номер или название>)", required=True),
            _col("name", "название по реестру", required=True),
            _col("kind", "юрисдикция", required=True, values={"ru": "российское", "foreign": "иностранное"}),
            _col("country", "страна, код ISO 3166-1 alpha-2"),
            _col("inn", "ИНН российского юрлица (10 цифр)"),
            _col("ogrn", "ОГРН"),
            _col("lei", "код LEI (GLEIF)"),
             _col("status", "состояние", required=True,
                  values={"active": "действует", "liquidated": "ликвидировано", "unknown": "не проверен"}),
        ],
        "edges.csv": [
            _col("subject", "кто: brand:<id>, tm:<номер знака> или org:<…>", required=True),
            _col("relation", "отношение", required=True, values={r: RELATION_NOTES[r] for r in store.RELATIONS}),
            _col("object", "на кого: org:<…>, tm:<номер>, retailer:<сеть> или end:<код> (end_codes)", required=True),
            _col("share", "доля, % (0–100); пусто — не указана"),
            _col("level", "уровень подтверждения", required=True, values=dict(LEVELS)),
            _col("valid_from", f"с какой даты связь действует по источнику, {dates}"),
            _col("checked_at", "когда связь последний раз подтверждена источником, ISO 8601", required=True),
            _col("source_ids", "источники связи (id из sources.csv)", required=True, many=True),
            _col("declaration_numbers", "номера документов реестра деклараций", many=True),
        ],
        "sources.csv": [
            _col("id", "id источника", required=True),
            _col("url", "адрес", required=True),
            _col("kind", "вид источника", required=True, values={k: SOURCE_KIND_NOTES[k] for k in store.SOURCE_KINDS}),
            _col("publisher", "издатель", required=True),
            _col("retrieved_at", "когда получен, ISO 8601", required=True),
        ],
        "categories.csv": [
            _col("id", "код ниши или раздела", required=True), _col("name", "название", required=True),
            _col("parent_id", "раздел верхнего уровня"), _col("crawled_at", "последний обход"),
            _col("full_at", "последний полный обход"), _col("partial", "1 при неполном обходе", required=True),
            _col("listed", "товары по спискам магазинов"), _col("fresh_items", "свежие товары", required=True),
            _col("owned_items", "из них с установленной группой", required=True),
        ],
        "changes.csv": [
            _col("build", "номер сборки", required=True), _col("date", "дата", required=True),
            _col("kind", "top или edge", required=True), _col("change", "тип изменения", required=True),
            _col("brand", "марка для top"), _col("subject", "субъект звена"), _col("relation", "отношение"),
            _col("object", "объект звена"), _col("before", "предыдущее значение в JSON"),
            _col("after", "новое значение в JSON"), _col("before_basis", "прежнее основание"),
            _col("after_basis", "новое основание"), _col("names", "названия юрлиц в JSON"),
        ],
        "shelf.csv": [
            _col("shelf_date", f"дата последнего наблюдения полки, {dates}", required=True),
            _col("category_id", "ниша каталога", required=True),
            _col("brand_id", "марка из brands.csv", required=True),
            _col("items", "число свежих товаров марки в нише", required=True),
        ],
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_dataset(path: Path, data: dict, settings) -> None:
    names = {o["id"]: o["name"] for o in data["orgs"]}
    columns = dataset_columns(settings)

    def header(name: str) -> list[str]:
        return [c["name"] for c in columns[name]]

    rows = {
        "brands.csv": [[b["id"], b["name"], b["kind"], ";".join(b["categories"]), ";".join(b["retailers"]),
                        ";".join(b["tops"]), ";".join(names.get(t, "") for t in b["tops"]), b["as_of"] or "",
                        next((c["start"] for c in b["chains"]), "none")]
                       for b in data["brands"]],
        "orgs.csv": [[o[c] or "" for c in header("orgs.csv")] for o in data["orgs"]],
        "edges.csv": [[e["subject"], e["relation"], e["object"], "" if e["share"] is None else e["share"], e["level"],
                        e["valid_from"] or "", e["checked_at"], ";".join(map(str, e["sources"])),
                        ";".join(dict.fromkeys(decl["number"] for decl in e["declarations"]))] for e in data["edges"]],
        "sources.csv": [[s["id"], s["url"], s["kind"], s["publisher"], s["retrieved_at"]] for s in data["sources"]],
        "categories.csv": [[c["id"], c["name"], c["parent"], cov["crawled_at"], cov["full_at"],
                            int(cov["partial"]), cov["listed"], cov["fresh_items"], cov["owned_items"]]
                           for c in data["categories"] for cov in [c["coverage"]]],
        "changes.csv": [[json.dumps(c[k], ensure_ascii=False, sort_keys=True) if k in ("before", "after", "names")
                         else c.get(k) for k in header("changes.csv")] for c in data["changes"]],
        "shelf.csv": [[data["meta"]["shelf_date"], c, b["id"], n] for b in data["brands"]
                      for c, n in sorted(b["shelf"].items())],
    }
    for name, table in rows.items():
        _write_csv(path / name, header(name), table)
    (path / "LICENSE.txt").write_text(LICENSE_TEXT + "\n".join(f"- {a}" for a in ATTRIBUTION) + "\n",
                                      encoding="utf-8")
    meta = data["meta"]
    checked = sorted(b["as_of"] for b in data["brands"] if b["as_of"])
    files = [{"name": name, "bytes": (path / name).stat().st_size, "sha256": _sha256(path / name),
              "rows": len(rows[name]) if name in rows else None, "columns": columns.get(name, [])}
             for name in [*rows, "LICENSE.txt"]]
    # без времени выгрузки (generated_at, built_at): паспорт копируется на сайт, а сайт на тех же данных — те же байты
    _write_json(path / MANIFEST, {
        "schema": DATASET_SCHEMA, "build_id": meta["data_build"], "data_date": meta["data_date"],
        "dataset_id": _dataset_id(files), "quality": meta["quality"],
        "shelf_date": meta["shelf_date"],
        "chains_checked": {"from": checked[0] if checked else None, "to": checked[-1] if checked else None},
        "license": {"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/",
                    "attribution": "«Кто владеет», ktovladeet.ru", "sources": ATTRIBUTION},
        "rules": DATASET_RULES, "end_codes": {code: END_LABELS[code] for code in store.END_CODES},
        "compatibility": COMPATIBILITY, "files": files})


class ExportError(ValueError):
    """Выгрузка не прошла проверку: ссылка в никуда, пустое обязательное поле, файл датасета не по паспорту."""


def _dataset_id(files: list[dict]) -> str:
    encoded = json.dumps(sorted((f["name"], f["sha256"]) for f in files), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]


def _check_dataset(dataset: Path) -> list[str]:
    """Файлы датасета против manifest.json: SHA-256 и размер, заголовки, обязательные поля и перечисления."""
    # Одна лишняя ошибка показывает, что список диагностики неполный.
    return list(islice(_dataset_errors(dataset), MAX_ERRORS + 1))


def _dataset_errors(dataset: Path) -> Iterable[str]:
    manifest = json.loads((dataset / MANIFEST).read_text(encoding="utf-8"))
    listed = {f["name"] for f in manifest["files"]}
    required = dataset_columns()
    if manifest.get("schema") != DATASET_SCHEMA:
        yield "manifest.json: неизвестная версия схемы датасета"
    if manifest.get("dataset_id") != _dataset_id(manifest["files"]):
        yield "manifest.json: неверный идентификатор датасета"
    if len(listed) != len(manifest["files"]):
        yield "manifest.json: повторяющиеся файлы"
    for missing in sorted((required.keys() | {"LICENSE.txt"}) - listed):
        yield f"{missing}: обязательного файла нет в manifest.json"
    for p in sorted(dataset.iterdir()):
        if p.name != MANIFEST and p.name not in listed:
            yield f"{p.name}: файла нет в manifest.json"
    for f in manifest["files"]:
        if Path(f["name"]).name != f["name"] or f["name"] in ("", ".", "..", MANIFEST):
            yield "manifest.json: недопустимое имя файла"
            continue
        columns = f["columns"]
        if f["name"] in required:
            baseline = required[f["name"]]
            if [(c["name"], c["required"], c["list"]) for c in columns[:len(baseline)]] != [
                    (c["name"], c["required"], c["list"]) for c in baseline]:
                yield f"{f['name']}: описание колонок не соответствует схеме"
                continue
        if f["name"].endswith(".csv") and not columns:
            yield f"{f['name']}: не описаны колонки"
            continue
        file = dataset / f["name"]
        if not file.is_file():
            yield f"{f['name']}: файла нет"
            continue
        if (_sha256(file), file.stat().st_size) != (f["sha256"], f["bytes"]):
            yield f"{f['name']}: SHA-256 или размер не совпадают с manifest.json"
            continue
        if not columns:
            continue
        checks = [(i, c) for i, c in enumerate(columns) if c["required"] or "values" in c]
        with file.open(encoding="utf-8", newline="") as fh:
            reader = csv.reader(fh)
            if next(reader, None) != [c["name"] for c in columns]:
                yield f"{f['name']}: заголовок не совпадает с manifest.json"
                continue
            rows = 0
            for rows, row in enumerate(reader, 1):
                n = rows + 1
                if len(row) != len(columns):
                    yield f"{f['name']}, строка {n}: неверное число ячеек"
                    continue
                for i, col in checks:
                    value = row[i]
                    if col["required"] and not value:
                        yield f"{f['name']}, строка {n}: пустое поле {col['name']}"
                    if "values" in col and value:
                        for part in value.split(";") if col["list"] else (value,):
                            if part and part not in col["values"]:
                                yield f"{f['name']}, строка {n}: {col['name']} = {part!r} нет среди values"
                                break
            if rows != f["rows"]:
                yield f"{f['name']}: {rows} строк вместо {f['rows']} в manifest.json"


def _check_shelf(dataset: Path, brands: list[dict], categories: list[dict], shelf_date: str | None) -> list[str]:
    expected = {(b["id"], c): n for b in brands for c, n in b["shelf"].items()}
    if any(type(n) is not int or n <= 0 for n in expected.values()):
        return ["brands.json: число товаров в нише должно быть положительным целым"]
    actual = {}
    with (dataset / "shelf.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["brand_id"], row["category_id"]
            if key in actual or row["shelf_date"] != shelf_date or not row["items"].isascii() or not row["items"].isdigit():
                return ["shelf.csv: повтор пары, неверная дата или число товаров"]
            actual[key] = int(row["items"])
    if actual != expected:
        return ["shelf.csv: количества товаров не совпадают с brands.json"]
    owned = {b["id"] for b in brands if b["tops"]}
    counts = defaultdict(lambda: [0, 0])
    for (brand, category), n in expected.items():
        counts[category][0] += n
        counts[category][1] += n if brand in owned else 0
    children = defaultdict(list)
    for category in categories:
        children[category["parent"]].append(category["id"])
    for category in categories:
        c = category["id"]
        ids = [c, *children[c]]
        coverage = category["coverage"]
        if (coverage["fresh_items"], coverage["owned_items"]) != tuple(sum(counts[x][i] for x in ids) for i in (0, 1)):
            return [f"categories.json: охват полки {c} не совпадает с shelf.csv"]
    return []


def verify(export_dir: Path) -> None:
    """Независимая проверка выгрузки до сборки сайта: каждое ребро ссылается на бренд, юрлицо, знак, сеть или код конца
    из выгрузки, каждый список sources — на её источники, обязательные поля не пусты, датасет — по manifest.json.
    Нарушения — ExportError со списком: шаг site падает, и publish в цикле не запускается."""
    def load(name: str):
        return json.loads((export_dir / f"{name}.json").read_text(encoding="utf-8"))

    brands, orgs, edges, sources = load("brands"), load("orgs"), load("edges"), load("sources")
    meta, trademarks = load("meta"), load("trademarks")
    known = {"brand": {b["id"] for b in brands}, "org": {o["id"][4:] for o in orgs},
             "tm": {t["id"][3:] for t in trademarks}, "end": set(store.END_CODES), "retailer": set(meta["retailers"])}
    for file in export_dir.rglob("*"):
        if file.is_symlink():
            raise ExportError("символическая ссылка в выгрузке")
        if file.suffix in (".json", ".csv") and file.is_file():
            with file.open(encoding="utf-8") as stream:
                if find_leaks(stream):
                    raise ExportError("обнаружен возможный ИНН физлица в " + file.name)
    source_ids = {s["id"] for s in sources}
    references = set()
    categories = load("categories")
    category_ids = {c["id"] for c in categories}
    errors: list[str] = []

    def required(where: str, item: dict, fields: tuple[str, ...]) -> None:
        errors.extend(f"{where} {item.get(fields[0]) or '?'}: пустое поле {f}" for f in fields
                      if item.get(f) in (None, "", []))

    def cited(where: str, ids) -> None:
        errors.extend(f"{where}: источник {sid} не найден в sources.json" for sid in ids if sid not in source_ids)

    for e in edges:
        where = f"ребро {e['subject']}|{e['relation']}|{e['object']}"
        required("ребро", e, ("subject", "relation", "object", "level", "checked_at", "sources"))
        for side in ("subject", "object"):
            kind, _, rest = (e[side] or "").partition(":")
            if rest not in known.get(kind, ()):
                errors.append(f"{where}: неизвестный {'субъект' if side == 'subject' else 'объект'} {e[side]}")
        if e["relation"] not in store.RELATIONS or e["level"] and e["level"] not in LEVELS:
            errors.append(f"{where}: неизвестное отношение или уровень")
        refs = [*e["sources"], *(x["source"] for x in e.get("transfers", []))]
        cited(where, refs)
        references.update(refs)
    if source_ids - references:
        errors.append("sources.json: источники без опубликованных звеньев")
    if any(c["parent"] and c["parent"] not in category_ids for c in categories):
        errors.append("categories.json: неизвестный родитель")
    for b in brands:
        if not re.fullmatch(r"[a-z0-9-]+", b.get("id") or ""):
            errors.append("недопустимый id марки")
        if (set(b["categories"]) | set(b["shelf"])) - category_ids:
            errors.append("brands.json: неизвестная категория")
        required("бренд", b, ("id", "name", "kind"))
        if {c["top"] for c in b["chains"] if c["top"]} != set(b["tops"]):
            errors.append(f"бренд {b['id']}: вершины цепочек не совпадают с tops")
        for c in b["chains"]:
            for s in c["steps"]:
                cited(f"бренд {b['id']}, звено {s['kind']} {s['ref']}", s["sources"])
    for o in orgs:
        if not re.fullmatch(r"[a-z0-9-]+", o.get("slug") or ""):
            errors.append("недопустимый адрес юрлица")
        required("юрлицо", o, ("id", "slug", "name", "kind"))
        for link in o["owners"] + o["ends"]:
            cited(f"юрлицо {o['id']}", link["sources"])
    for s in sources:
        required("источник", s, ("id", "url", "kind", "publisher", "retrieved_at"))
    errors += _check_dataset(export_dir / "dataset")
    if not errors:
        errors += _check_shelf(export_dir / "dataset", brands, categories, meta["shelf_date"])
    if errors:
        more = f" (показаны первые {MAX_ERRORS} ошибок)" if len(errors) > MAX_ERRORS else ""
        raise ExportError(f"выгрузка не прошла проверку: {'; '.join(errors[:MAX_ERRORS])}{more}")


def run(con: sqlite3.Connection, settings, out_dir: Path | None = None) -> dict[str, int]:
    build_id = resolve.latest_ok_build(con)
    if build_id is None:
        raise RuntimeError("нет принятой сборки: сначала python -m brands resolve")
    data = collect(con, settings, build_id)
    out = out_dir or settings.export_dir
    with staging(out) as tmp:
        for name in JSON_FILES:
            _write_json(tmp / f"{name}.json", data[name])
        _write_dataset(tmp / "dataset", data, settings)
    return {"build": build_id, "brands": len(data["brands"]), "orgs": len(data["orgs"]),
            "sources": len(data["sources"])}
