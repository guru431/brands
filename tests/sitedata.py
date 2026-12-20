"""Синтетическая выгрузка для тестов сайта: две принятые сборки над небольшим графом.

Сборка 1 (2026-10-01): «Добрый» (знак → «Мултон Партнерс» → Coca-Cola HBC Holdings B.V. → Coca-Cola HBC AG, публичная
компания), СТМ «Моя цена» (АО «Тандер» → ПАО «Магнит», акционеры АО не раскрываются), «Пустой» (без цепочки),
«Тёмный» (производитель с HTML в названии, знак другой группы — не подтверждён), «Петля» (A контролируется B, у B
физлица 40%), Rich без производителя. На полке 10 товаров: «Добрый» 3 и Rich 1 в соках, «Моя цена» 2 и «Пустой» 2 в
воде, «Тёмный» 1 в газировке, «Петля» 1 в чае и квасе.
Сборка 2 (2026-10-08): у Rich появляется производитель «Мултон Партнерс» (верхний владелец добавлен), у производителя
«Тёмного» — владелец из одной статьи (не подтверждено).
"""
from __future__ import annotations

import datetime as dt

from brands import clock, export, resolve, store

MULTON = "org:ru:7701215046"
HOLDINGS = "org:xx:NL:58229906"
AG = "org:xx:CH:CHE-000.000.001"
TANDER = "org:ru:2310031475"
MAGNIT = "org:ru:2309085638"
NASTY = "org:ru:7800000002"
LOOP_A = "org:ru:7800000003"
LOOP_B = "org:ru:7800000004"
NASTY_NAME = 'ООО «<script>alert(1)</script> "Кавычки"»'
FIRST_BUILD = dt.datetime(2026, 10, 1, 12, 0, tzinfo=dt.timezone.utc)


def add(con, subject, relation, obj, kind, publisher, tag, **kw):
    sid = store.add_source(con, url=f"https://{publisher}/{tag}", kind=kind, publisher=publisher,
                           content=f"{publisher}{tag}".encode())
    llm = kind == "press"
    store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=sid,
                    method="llm" if llm else "parser", quote="sha256:t" if llm else None, **kw)


def shelf(con, brand_id: str, category: str, n: int, maker: str | None = None) -> None:
    """n товаров бренда на полке; maker — id юрлица без «org:», которое этикетка называет производителем."""
    norm = f"завод {maker}" if maker else None
    if maker:
        con.execute("INSERT OR IGNORE INTO manufacturer_name(name_norm, raw_name, org_id, status, method, confidence, "
                    "resolved_at) VALUES (?, ?, ?, 'resolved', 'parser', 1.0, ?)", (norm, norm, maker, clock.now_iso()))
    sid = store.add_source(con, url=f"https://magnit.ru/product/{brand_id}", kind="retailer", publisher="magnit.ru",
                           content=f"shelf:{brand_id}".encode())
    for i in range(n):
        con.execute("INSERT INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, "
                    "category_id, url, source_id, brand_id, observed_at) VALUES ('magnit', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"{brand_id}-{i}", f"Товар {i}", brand_id, norm, norm, category,
                     f"https://magnit.ru/product/{brand_id}-{i}", sid, brand_id, clock.now_iso()))


def _first(con) -> None:
    for name, category in (("Добрый", "juice"), ("Rich", "juice"), ("Моя цена", "water"), ("Пустой", "water"),
                           ("Тёмный", "soda"), ("Петля", "tea-kvass")):
        store.upsert_brand(con, name, category)
    for org in (store.Org(id="ru:7701215046", name="ООО «Мултон Партнерс»", kind="ru", inn="7701215046",
                          ogrn="1027700001111", country="RU"),
                store.Org(id="xx:NL:58229906", name="Coca-Cola HBC Holdings B.V.", kind="foreign", country="NL",
                          reg_no="58229906"),
                store.Org(id="xx:CH:CHE-000.000.001", name="Coca-Cola HBC AG", kind="foreign", country="CH",
                          reg_no="CHE-000.000.001", lei="549300EFP3TNG7JGVE97"),
                store.Org(id="ru:2310031475", name="АО «Тандер»", kind="ru", inn="2310031475", country="RU"),
                store.Org(id="ru:2309085638", name="ПАО «Магнит»", kind="ru", inn="2309085638", country="RU"),
                store.Org(id="ru:7800000002", name=NASTY_NAME, kind="ru", inn="7800000002", country="RU"),
                store.Org(id="ru:7800000003", name="ООО «Петля-А»", kind="ru", inn="7800000003", country="RU"),
                store.Org(id="ru:7800000004", name="ООО «Петля-Б»", kind="ru", inn="7800000004", country="RU")):
        store.upsert_org(con, org)
    for reg_no, reg, exp, inn in (("999001", "1998-05-01", "2028-05-01", "7701215046"),
                                  ("999002", "2001-01-01", "2021-01-01", "7800000003")):
        con.execute("INSERT INTO tm_registry(reg_no, reg_date, expiry_date, actual, card_url, dataset_version, "
                    "holder_inn) VALUES (?, ?, ?, 1, ?, 'v', ?)",
                    (reg_no, reg, exp, f"https://www1.fips.ru/fips_servl/fips_servlet?DB=RUTM&DocNumber={reg_no}", inn))
    for brand in ("dobryy", "rich", "moya-tsena", "pustoy", "temnyy", "petlya"):
        add(con, f"brand:{brand}", "sold_in", "retailer:magnit", "retailer", "magnit.ru", brand)
    add(con, "brand:dobryy", "manufacturer", MULTON, "retailer", "magnit.ru", "dobryy")
    add(con, "brand:dobryy", "uses_trademark", "tm:999001", "press", "brands.example.ru", "d")
    add(con, "tm:999001", "holder", MULTON, "registry", "rospatent", "csv")
    add(con, MULTON, "owner", HOLDINGS, "registry", "egrul", "m", share_exact=100.0, valid_from="2005-06-01")
    add(con, HOLDINGS, "owner", AG, "registry", "gleif", "nl")
    add(con, AG, "chain_end", "end:public_company", "registry", "gleif", "ch")
    add(con, "brand:moya-tsena", "manufacturer", TANDER, "retailer", "magnit.ru", "moya-tsena")
    add(con, TANDER, "owner", MAGNIT, "registry", "egrul", "t", share_exact=100.0)
    add(con, MAGNIT, "chain_end", "end:ao_not_disclosed", "registry", "egrul", "pm")
    add(con, "brand:temnyy", "manufacturer", NASTY, "retailer", "magnit.ru", "temnyy")
    add(con, "brand:temnyy", "uses_trademark", "tm:999002", "press", "news.example", "t")
    add(con, "tm:999002", "holder", LOOP_A, "registry", "rospatent", "csv")
    add(con, "brand:petlya", "manufacturer", LOOP_A, "retailer", "magnit.ru", "petlya")
    add(con, LOOP_A, "owner", LOOP_B, "registry", "egrul", "a", share_exact=60.0)
    add(con, LOOP_B, "chain_end", "end:persons", "registry", "egrul", "b", share_exact=40.0)
    # полка: 10 товаров; производитель в строках назван — иначе resolve.shelf_makers снимет звенья с этикеток
    shelf(con, "dobryy", "juice", 3, "ru:7701215046")
    shelf(con, "rich", "juice", 1, "ru:7701215046")
    shelf(con, "moya-tsena", "water", 2, "ru:2310031475")
    shelf(con, "pustoy", "water", 2)
    shelf(con, "temnyy", "soda", 1, "ru:7800000002")
    shelf(con, "petlya", "tea-kvass", 1, "ru:7800000003")


def _second(con) -> None:
    add(con, "brand:rich", "manufacturer", MULTON, "retailer", "magnit.ru", "rich")
    add(con, NASTY, "owner", AG, "press", "news.example", "n")


def make_export(con, settings):
    """Граф → две принятые сборки → выгрузка в settings.export_dir. Возвращает каталог выгрузки."""
    now = clock.now()
    clock.set_now(FIRST_BUILD)
    try:
        _first(con)
        assert resolve.run(con, settings).status == "ok"
    finally:
        clock.set_now(now)
    _second(con)
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    return settings.export_dir


def namesake_export(con, settings):
    """Выгрузка с тёзками: «Пустой» назван «Добрый», стоит в сырах и несёт ключ названия dobryy — как бренд,
    отделённый по [brand_namesakes]."""
    export_dir = make_export(con, settings)
    con.execute("UPDATE brand SET name = 'Добрый' WHERE id = 'pustoy'")
    con.execute("UPDATE brand_alias SET alias_norm = 'dobryy@dairy' WHERE brand_id = 'pustoy'")
    con.execute("UPDATE shelf_item SET category_id = 'cheese' WHERE brand_id = 'pustoy'")
    con.execute("UPDATE brand_category SET category_id = 'cheese' WHERE brand_id = 'pustoy'")
    export.run(con, settings)
    return export_dir
