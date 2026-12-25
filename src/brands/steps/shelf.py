"""Шаг 1. Полка: бренды и производители в категориях «Магнита» из конфига ([magnit.categories]). Берутся только факты.
Итоги обхода — по строке на магазин и категорию за прогон в shelf_crawl: по ним сайт отличает неполный обход."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter

from brands import clock, problems, store
from brands.db import tx
from brands.http import FetchError
from brands.norm import is_generic, match_key, org_query
from brands.persons import is_individual, mask_person_inns
from brands.sources import magnit

_UPSERT_ITEM = (
    "INSERT INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, category_id, url, "
    "source_id, brand_id, observed_at) VALUES ('magnit', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(retailer, sku) DO UPDATE SET name = excluded.name, brand_raw = excluded.brand_raw, "
    "manufacturer_raw = excluded.manufacturer_raw, manufacturer_norm = excluded.manufacturer_norm, "
    "category_id = excluded.category_id, url = excluded.url, source_id = excluded.source_id, "
    "brand_id = excluded.brand_id, observed_at = excluded.observed_at "
    "WHERE excluded.observed_at > shelf_item.observed_at OR "
    "(excluded.observed_at = shelf_item.observed_at AND excluded.category_id <= shelf_item.category_id)"
)


INDIVIDUAL = "индивидуальный предприниматель"


def _forget_individuals(con: sqlite3.Connection) -> None:
    """ФИО предпринимателей, записанные до появления фильтра, заменяются обезличенной подписью."""
    with tx(con):
        for (raw,) in con.execute("SELECT DISTINCT manufacturer_raw FROM shelf_item").fetchall():
            if raw and raw != INDIVIDUAL and (is_individual(raw) or mask_person_inns(raw) != raw):
                con.execute("UPDATE shelf_item SET manufacturer_raw = ?, manufacturer_norm = NULL "
                            "WHERE manufacturer_raw = ?", (INDIVIDUAL, raw))
        for (raw,) in con.execute("SELECT raw_name FROM manufacturer_name").fetchall():
            if is_individual(raw) or mask_person_inns(raw) != raw:
                con.execute("DELETE FROM manufacturer_name WHERE raw_name = ?", (raw,))


def run(con: sqlite3.Connection, http, settings) -> dict[str, int]:
    _forget_individuals(con)
    counts = {"pages": 0, "products": 0, "skipped": 0, "brands_new": 0, "errors": 0}
    # бренд и производитель в карточке от магазина не зависят, а адрес с другим shopCode мимо кеша: пара
    # (карточка, категория) читается за прогон один раз — категория бренда по-прежнему берётся из каждой категории
    read: set[tuple[str, str]] = set()
    failures = Counter()
    run_at = clock.now_iso()
    for shop in settings.magnit_shops:
        for cat_path, category_id in settings.magnit_categories.items():
            seen: set[str] = set()
            card_errors = 0
            reason = "max_pages"  # цикл дошёл до max_pages, а новые товары ещё шли
            for page in range(1, settings.magnit_max_pages + 1):
                url = magnit.category_url(cat_path, shop=shop, shop_type=settings.magnit_shop_type, page=page)
                counts["pages"] += 1
                try:
                    fetched = http.get(url, max_age_days=None, headers=magnit.shop_cookie(shop))
                except FetchError:
                    fetched = None
                if fetched is None or fetched.status != 200:
                    counts["errors"] += 1
                    reason = "first_page_error" if page == 1 else "page_error"
                    break
                html = fetched.text()
                if magnit.page_shop(html) != shop:
                    # cookie не сработала (редирект её сбросил, сайт сменил механизм, в кеше страница без cookie):
                    # это каталог магазина по умолчанию — полка тихо свелась бы к одному магазину
                    counts["errors"] += 1
                    reason = "shop_mismatch"
                    break
                fresh = [p for p in magnit.parse_category(html) if p not in seen]
                if not fresh:
                    reason = "category_format" if page == 1 and not magnit.empty_category(html) else None
                    counts["errors"] += reason is not None
                    break
                seen.update(fresh)
                for path in fresh:
                    if (path, category_id) in read:
                        continue
                    result = read_product(con, http, settings, shop, path, category_id, counts, observed_at=run_at)
                    if result == "error":
                        card_errors += 1
                    else:
                        read.add((path, category_id))
            if card_errors:
                counts["card_errors"] = counts.get("card_errors", 0) + card_errors
                counts["errors"] += card_errors
                reason = reason or "card_error"
            if reason:
                failures[reason] += 1
            with tx(con):
                con.execute("INSERT INTO shelf_crawl(run_at, shop, category_id, path, pages, products, complete, reason) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (run_at, shop, category_id, cat_path, page, len(seen), int(reason is None), reason))
    pairs = len(settings.magnit_shops) * len(settings.magnit_categories)
    if pairs and failures.total() == pairs and counts["errors"] and not read:
        latest = con.execute("SELECT max(observed_at) FROM shelf_item").fetchone()[0]
        reason, number = failures.most_common(1)[0]
        problems.report(settings, "source:shelf", "Магнит: сорван обход полки",
                        f"Без результата все пары магазина и категории ({pairs}). "
                        f"Основная причина — {reason} ({number}). Последние данные — {latest[:10] if latest else 'нет'}.",
                        "Проверить shelf_crawl, выбранный магазин и разметку каталога.")
    elif pairs and (read or failures.total() < pairs):
        problems.clear(settings, "source:shelf")
    if pairs and not failures:
        _check_coverage(con, settings, run_at)
    return counts


def _check_coverage(con, settings, run_at):
    products = con.execute("SELECT COALESCE(SUM(products),0) FROM shelf_crawl WHERE run_at=?", (run_at,)).fetchone()[0]
    ratio = con.execute("SELECT COALESCE(AVG(COALESCE(manufacturer_raw,'') != ''),0) FROM shelf_item "
                        "WHERE observed_at=?", (run_at,)).fetchone()[0]
    previous = json.loads(store.meta_get(con, "shelf:coverage") or "{}")
    current = {"products": products, "maker_ratio": round(ratio, 4)}
    if any(n < previous.get(key, 0) * (1 - settings.shelf_drop_ratio) for key, n in current.items()):
        problems.report(settings, "source:shelf:coverage", "Упало покрытие каталога",
                        f"Предыдущий полный обход {previous}, текущий {current}.",
                        "Проверить состав выборки, разметку и чтение этикеток.")
    else:
        problems.clear(settings, "source:shelf:coverage")
        store.meta_set(con, "shelf:coverage", json.dumps(current))


def read_product(con, http, settings, shop: str, path: str, category_id: str, counts: dict, *,
                 max_age_days: float = 25, on_shelf: bool = True, expected_sku: str | None = None,
                 observed_at: str | None = None) -> str:
    """Карточка товара → бренд, производитель, строка shelf_item; max_age_days=0 — без кеша (перепроверка).
    on_shelf=False — карточку открыли по адресу, а не нашли в разделе каталога (перепроверка): дата, когда товар
    видели на полке, остаётся прежней — по ней считается срок свежести полки (export.SHELF_FRESH_DAYS).
    От карточки остаётся только JSON-LD Product (magnit.product_only): отзывы с именами авторов не хранятся."""
    try:
        fetched = http.get(magnit.product_url(path, shop=shop, shop_type=settings.magnit_shop_type),
                           max_age_days=None if magnit.unsafe_path(path) else max_age_days, keep=magnit.product_only)
    except FetchError:
        counts["skipped"] += 1
        return "error"
    if fetched.status != 200 or not fetched.content.strip():
        counts["skipped"] += 1
        return "error"
    item = magnit.parse_product(fetched.text(), path=path, expected_sku=expected_sku)
    if item is None:
        counts["skipped"] += 1
        return "error"
    if expected_sku is not None and item.sku != expected_sku:
        counts["replaced"] = counts.get("replaced", 0) + 1
        return "replaced"
    if is_generic(item.brand, settings.generic_brand_names) or not match_key(item.brand):
        counts["skipped"] += 1
        return "skipped"
    maker = INDIVIDUAL if is_individual(item.manufacturer) else item.manufacturer
    # вариант написания марки ([brand_variants]) заводится её брендом; написание карточки остаётся в brand_raw;
    # тёзка в своём разделе ([brand_namesakes]) — отдельным брендом
    brand = settings.brand_variants.get(match_key(item.brand), item.brand)
    section = settings.namesake_section(match_key(brand), category_id)
    with tx(con):
        seen = None if on_shelf else con.execute("SELECT observed_at FROM shelf_item WHERE retailer = 'magnit' "
                                                 "AND sku = ?", (item.sku,)).fetchone()
        if not on_shelf and not seen:
            counts["skipped"] += 1
            return "skipped"
        known = con.execute("SELECT 1 FROM brand_alias WHERE alias_norm = ?",
                            (store.namesake_key(match_key(brand), section),)).fetchone()
        brand_id = store.upsert_brand(con, brand, category_id, section)
        counts["brands_new"] += 0 if known else 1
        url = item.url or magnit.BASE + path
        if magnit.unsafe_path(url):
            url = f"{magnit.BASE}/product/{item.sku}"
        source_id = store.add_source(con, url=url, kind="retailer", publisher="magnit.ru",
                                      content=fetched.content, retrieved_at=fetched.fetched_at)
        maker_norm = org_query(maker) if maker and maker != INDIVIDUAL else None  # ИП в ЕГРЮЛ не ищем
        con.execute(_UPSERT_ITEM, (item.sku, item.name, item.brand, maker, maker_norm, category_id,
                                   url, source_id, brand_id,
                                    seen[0] if seen else observed_at or clock.now_iso()))
        store.add_claim(con, subject=store.ref("brand", brand_id), relation="sold_in", obj="retailer:magnit",
                        source_id=source_id, method="parser")
        if maker_norm:
            con.execute("INSERT OR IGNORE INTO manufacturer_name(name_norm, raw_name) VALUES (?, ?)",
                        (maker_norm, maker))
    counts["products"] += 1
    return "read"
