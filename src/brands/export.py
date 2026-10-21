"""Выгрузка последней принятой сборки: JSON для сайта (план 2) и открытый датасет под CC BY 4.0."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import shutil
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from brands import clock, owner_pages, resolve
from brands.display import org_display
from brands.fsutil import replace_dir
from brands.norm import is_generic, norm_name, translit

INDEX_LEVELS = {"registry", "company_report"}
# Версия контракта выгрузки: 2 — orgs[].top, edges[].rechecked_at (план 2б); 3 — meta.data_date, meta.stale_days;
# 4 — brands[].shelf, orgs[].display (сайт 3); 5 — orgs[].retailer, meta.shelf_fresh_days; 6 — categories[].coverage
# (охват и свежесть полки по итогам обхода), meta.shelf_date. Сайт собирается только на своей версии.
CONTRACT = 6
# Окно свежей полки для долей (решение владельца 2026-10-12) — общее со сборкой: resolve.shelf_cutoff.
SHELF_FRESH_DAYS = resolve.SHELF_FRESH_DAYS
JSON_FILES =("meta", "brands", "orgs", "groups", "categories", "trademarks", "edges", "sources", "changes")
ATTRIBUTION = [
    "Реестр товарных знаков: Роспатент, открытые данные (CC BY 3.0), https://rospatent.gov.ru/opendata/7730176088-tz",
    "Сведения ЕГРЮЛ: ФНС России, выписки https://egrul.nalog.ru",
    "Материнские компании иностранных юрлиц: GLEIF (CC0), https://www.gleif.org",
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
RECHECKED_SQL = ("SELECT c.subject, c.relation, c.object, MAX(k.checked_at) FROM claim_check k "
                 "JOIN claim c ON c.id = k.claim_id WHERE k.result = 'confirmed' "
                 "GROUP BY c.subject, c.relation, c.object")
# Дата данных — последняя принятая сборка с изменениями, а без изменений — первая принятая: ночная сборка на тех же
# данных её не сдвигает, и сайт собирается в те же байты. Наблюдение полки новее этой сборки сдвигает дату к себе
# (collect): товары читаются из живой shelf_item, и обход меняет доли без записи в журнале изменений.
DATA_DATE_SQL = ("SELECT substr(created_at, 1, 10) FROM build WHERE id = COALESCE("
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
    return f"{country.lower()}-{_slug_part(ident)}".strip("-")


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
    expired = row["expiry_date"] is not None and row["expiry_date"] < clock.today().isoformat()
    return "active" if row["actual"] and not expired else "expired"


def _step(kind: str, e: resolve.Edge, used: set[int], ref: str | None = None) -> dict:
    used.update(e.source_ids)
    return {"kind": kind, "ref": ref or e.object, "share": e.share_exact, "level": e.level,
            "sources": list(e.source_ids), "since": e.valid_from, "checked_at": e.checked_at}


def _chain(by_subject, brand_ref: str, start_kind: str, start: str, settings, used: set[int],
           controlled: frozenset[tuple[str, str]]) -> dict:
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
    path = resolve.walk_up(by_subject, start, controlled)
    for a, b in zip(path, path[1:]):
        edge = next(x for x in by_subject[a] if x.relation == "owner" and x.object == b)
        steps.append(_step("owner", edge, used))
    top = path[-1]
    steps += [_step("end", e, used) for e in by_subject.get(top, []) if e.relation == "chain_end"]
    owners_of_top = [e for e in by_subject.get(top, []) if e.relation == "owner" and e.level != "unconfirmed"]
    as_of = min(s["checked_at"] for s in steps)[:10] if steps else None
    stale = bool(as_of) and (clock.today() - dt.date.fromisoformat(as_of)).days > settings.stale_days
    return {"start": start_kind, "start_ref": start, "top": top,
            "joint": (resolve.controlling(by_subject, top, controlled) is None and len(owners_of_top) >= 2
                      and not resolve.control_conflict(by_subject, top, controlled)),
            "steps": steps, "as_of": as_of, "stale": stale}


def _crawl_runs(con: sqlite3.Connection) -> dict[str, dict[str, list[sqlite3.Row]]]:
    """Итоги обхода полки (shelf_crawl): категория → начало прогона → строки магазинов."""
    runs: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in con.execute("SELECT run_at, shop, category_id, products, complete FROM shelf_crawl ORDER BY id"):
        runs[r["category_id"]][r["run_at"]].append(r)
    return runs


def _coverage(ids: set[str], crawls, brands: list[dict], settings) -> dict:
    """Охват полки категории (ниши или раздела с его нишами) для блока «Выборка» сайта. Прогон полный, когда полны все
    его строки в этих нишах; listed — товаров в списках категорий за прогон, по магазинам (товар в двух магазинах —
    дважды): им сравнивается состав выборки. fresh_items и owned_items — свежие товары, как у долей, и те из них, у
    чьего бренда установлена группа. Итогов обхода нет (база до них) — поля обхода пусты."""
    runs: dict[str, list] = defaultdict(list)
    for c in sorted(ids):
        for run_at, rows in crawls.get(c, {}).items():
            runs[run_at] += rows
    order = sorted(runs)
    last = order[-1] if order else None
    full = [r for r in order if all(row["complete"] for row in runs[r])]
    shops: dict[str, bool] = {}
    for row in runs.get(last, []):
        shops[row["shop"]] = shops.get(row["shop"], True) and bool(row["complete"])
    place = {s: i for i, s in enumerate(settings.magnit_shops)}
    prev = [r for r in full if r < last] if last else []
    items = [(n, bool(b["tops"])) for b in brands for c, n in b["shelf"].items() if c in ids]
    return {"crawled_at": last[:10] if last else None,
            "shops": [{"code": s, "name": settings.magnit_shop_names.get(s), "complete": ok}
                      for s, ok in sorted(shops.items(), key=lambda s: (place.get(s[0], len(place)), s[0]))],
            "partial": not all(shops.values()),
            "full_at": full[-1][:10] if full else None,
            "listed": sum(row["products"] for row in runs[last]) if last else None,
            "listed_prev_full": sum(row["products"] for row in runs[prev[-1]]) if prev else None,
            "fresh_items": sum(n for n, _ in items), "owned_items": sum(n for n, owned in items if owned)}


def collect(con: sqlite3.Connection, settings, build_id: int) -> dict:
    edges = resolve.load_build_edges(con, build_id)
    by_subject = resolve.index(edges)
    by_object: dict[str, list[resolve.Edge]] = defaultdict(list)
    for e in edges:
        by_object[e.object].append(e)
    tops = resolve.load_build_tops(con, build_id)
    # контроль по отчёту группы — тот же расчёт, что при сборке: вершины брендов в top_owner посчитаны с ним
    controlled = resolve.consolidated(con, edges, owner_pages.load(settings.owner_pages_path))
    used: set[int] = {sid for e in edges for sid in e.source_ids}
    history: dict[str, list[dict]] = defaultdict(list)
    for r in con.execute(CHANGES_SQL + "AND c.entity LIKE 'top:brand:%' ORDER BY c.id", (build_id,)):
        c = _change(r)
        history[c["brand"]].append({"date": c["date"], "before": c["before"], "after": c["after"]})
    retailer_of = {f"org:ru:{inn}": key for key, inns in settings.retailer_inns.items() for inn in inns}
    shelf: dict[str, dict[str, int]] = defaultdict(dict)  # бренд → категория → товаров на полке
    latest = con.execute("SELECT MAX(observed_at) FROM shelf_item").fetchone()[0]
    for brand_id, category_id, n in con.execute(
            "SELECT brand_id, category_id, COUNT(*) FROM shelf_item WHERE observed_at >= ? GROUP BY 1, 2 "
            "ORDER BY 1, 2", (resolve.shelf_cutoff(con),)):
        shelf[brand_id][category_id] = n

    brands = []
    for row in con.execute("SELECT * FROM brand ORDER BY id"):
        ref = f"brand:{row['id']}"
        if ref not in tops or is_generic(row["name"], settings.generic_brand_names):
            continue  # псевдобренд, созданный до того, как его слова попали в конфиг, не публикуется
        start_kind, top_refs = tops[ref]
        own = by_subject.get(ref, [])
        chains = [_chain(by_subject, ref, start_kind, s, settings, used, controlled)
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
                "SELECT category_id FROM brand_category WHERE brand_id = ? ORDER BY 1", (row["id"],))],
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

    org_refs = sorted({r for e in edges for r in (e.subject, e.object) if r.startswith("org:")})
    slugs = org_slugs(org_refs)
    orgs = []
    for ref in org_refs:
        row = con.execute("SELECT * FROM org WHERE id = ?", (ref[4:],)).fetchone()
        if row is None:
            continue
        own = by_subject.get(ref, [])
        orgs.append({
            "id": ref, "slug": slugs[ref], "name": row["name"],
            "display": org_display(row["name"], ref[4:], settings.display_names),
            "name_en": row["name_en"], "kind": row["kind"],
            "country": row["country"], "country_raw": row["country_raw"], "inn": row["inn"], "ogrn": row["ogrn"],
            "lei": row["lei"], "status": row["status"], "top": resolve.walk_up(by_subject, ref, controlled)[-1],
            "retailer": retailer_of.get(ref),
            "owners": [{"ref": e.object, "share": e.share_exact, "level": e.level, "sources": list(e.source_ids),
                        "since": e.valid_from} for e in own if e.relation == "owner"],
            "ends": [{"code": e.object[4:], "share": e.share_exact, "level": e.level, "sources": list(e.source_ids)}
                     for e in own if e.relation == "chain_end"],
            "children": sorted({e.subject for e in by_object.get(ref, []) if e.relation == "owner"}),
            "trademarks": sorted({e.subject for e in by_object.get(ref, []) if e.relation == "holder"}),
            "brands": sorted(b["id"] for b in brands
                             if ref in b["tops"] or any(ref in (c["start_ref"], s["ref"])
                                                        for c in b["chains"] for s in c["steps"])),
        })

    groups: dict[str, dict] = {}
    for b in brands:
        for top in b["tops"]:
            group = groups.setdefault(top, {"org": top, "brands": [], "by_category": defaultdict(list)})
            group["brands"].append(b["id"])
            for category in b["categories"]:
                group["by_category"][category].append(b["id"])

    counts_by_category: dict[str, int] = defaultdict(int)
    for b in brands:
        for category in b["categories"]:
            counts_by_category[category] += 1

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
                           "status": _tm_status(row)})

    ids = sorted(used)
    sources = [] if not ids else [
        {"id": r["id"], "url": r["url"], "kind": r["kind"], "publisher": r["publisher"],
         "published_at": r["published_at"], "retrieved_at": r["retrieved_at"], "archive_url": r["archive_url"],
         "link_status": r["link_status"]}
        for r in con.execute(f"SELECT * FROM source WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)]

    rechecked = {f"{s}|{r}|{o}": at[:10] for s, r, o, at in con.execute(RECHECKED_SQL)}
    build = con.execute("SELECT created_at FROM build WHERE id = ?", (build_id,)).fetchone()
    data_date = con.execute(DATA_DATE_SQL, (build_id,)).fetchone()[0]
    crawls = _crawl_runs(con)
    return {
        "meta": {"build_id": build_id, "built_at": build["created_at"], "generated_at": clock.now_iso(),
                 "contract": CONTRACT, "data_date": max(data_date, latest[:10]) if latest else data_date,
                 "shelf_date": latest[:10] if latest else None,  # самое свежее наблюдение полки
                 "stale_days": settings.stale_days, "shelf_fresh_days": SHELF_FRESH_DAYS,
                 "license": "CC BY 4.0", "attribution": ATTRIBUTION, "retailers": settings.retailer_names,
                 "counts": {"brands": len(brands), "orgs": len(orgs), "edges": len(edges)}},
        "brands": brands, "orgs": orgs,
        "groups": [{**g, "by_category": dict(g["by_category"])} for _, g in sorted(groups.items())],
        "categories": [{"id": c.id, "name": c.name, "parent": c.parent, "brands": counts_by_category.get(c.id, 0),
                        "coverage": _coverage({c.id} | {s.id for s in settings.categories.values() if s.parent == c.id},
                                              crawls, brands, settings)}
                       for c in settings.categories.values()],
        "trademarks": trademarks,
        "edges": [{"subject": e.subject, "relation": e.relation, "object": e.object, "share": e.share_exact,
                   "level": e.level, "valid_from": e.valid_from, "checked_at": e.checked_at,
                   "rechecked_at": rechecked.get(e.key), "sources": list(e.source_ids)} for e in edges],
        "sources": sources,
        "changes": [_change(r) for r in con.execute(CHANGES_SQL + "ORDER BY c.id DESC LIMIT 500", (build_id,))],
    }


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _write_dataset(path: Path, data: dict) -> None:
    names = {o["id"]: o["name"] for o in data["orgs"]}
    _write_csv(path / "brands.csv", ["id", "name", "kind", "categories", "retailers", "top_owner_ids",
                                     "top_owner_names", "as_of"],
               [[b["id"], b["name"], b["kind"], ";".join(b["categories"]), ";".join(b["retailers"]),
                 ";".join(b["tops"]), ";".join(names.get(t, "") for t in b["tops"]), b["as_of"] or ""]
                for b in data["brands"]])
    cols = ["id", "name", "kind", "country", "inn", "ogrn", "lei", "status"]
    _write_csv(path / "orgs.csv", cols, [[o[c] or "" for c in cols] for o in data["orgs"]])
    _write_csv(path / "edges.csv", ["subject", "relation", "object", "share", "level", "valid_from", "checked_at",
                                    "source_ids"],
               [[e["subject"], e["relation"], e["object"], "" if e["share"] is None else e["share"], e["level"],
                 e["valid_from"] or "", e["checked_at"], ";".join(map(str, e["sources"]))] for e in data["edges"]])
    _write_csv(path / "sources.csv", ["id", "url", "kind", "publisher", "retrieved_at"],
               [[s["id"], s["url"], s["kind"], s["publisher"], s["retrieved_at"]] for s in data["sources"]])
    (path / "LICENSE.txt").write_text(LICENSE_TEXT + "\n".join(f"- {a}" for a in ATTRIBUTION) + "\n",
                                      encoding="utf-8")


def run(con: sqlite3.Connection, settings, out_dir: Path | None = None) -> dict[str, int]:
    build_id = resolve.latest_ok_build(con)
    if build_id is None:
        raise RuntimeError("нет принятой сборки: сначала python -m brands resolve")
    data = collect(con, settings, build_id)
    out = out_dir or settings.export_dir
    tmp = out.with_name(out.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    for name in JSON_FILES:
        _write_json(tmp / f"{name}.json", data[name])
    _write_dataset(tmp / "dataset", data)
    replace_dir(tmp, out)
    return {"build": build_id, "brands": len(data["brands"]), "orgs": len(data["orgs"]),
            "sources": len(data["sources"])}
