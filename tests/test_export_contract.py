"""Контракт выгрузки для сайта (план 2а, раздел 3 спецификации сайта)."""
import datetime as dt
import json
from dataclasses import replace

import pytest

from brands import clock, export, resolve, store
from sitedata import AG, HOLDINGS, MAGNIT, MULTON, NASTY, TANDER, add, make_export


@pytest.fixture
def out(con, settings):
    return make_export(con, settings)


def load(out, name):
    return json.loads((out / f"{name}.json").read_text(encoding="utf-8"))


def test_changes_have_date_and_uniform_shape(out):
    top, owner, maker = load(out, "changes")
    assert top == {"build": 2, "date": "2026-10-08", "change": "added", "kind": "top", "brand": "rich",
                   "before": [], "after": [AG], "before_basis": "none", "after_basis": "manufacturer",
                   "names": {AG: "Coca-Cola HBC AG"}}
    assert (owner["kind"], owner["subject"], owner["relation"], owner["object"]) == ("edge", NASTY, "owner", AG)
    assert owner["before"] is None and owner["after"] == {"level": "unconfirmed", "share": None}
    assert maker["subject"] == "brand:rich" and maker["after"] == {"level": "company_report", "share": None}


def test_changed_edge_from_journal_is_decoded(con, settings, out):
    build = con.execute("SELECT MAX(id) FROM build").fetchone()[0]
    con.execute("INSERT INTO change_log(build_id, entity, change, before, after) VALUES (?, ?, 'changed', ?, ?)",
                (build, f"edge:{MULTON}|owner|{HOLDINGS}", '["registry", 50.0]', '["registry", 100.0]'))
    export.run(con, settings)
    (change,) = [c for c in load(out, "changes") if c["change"] == "changed"]
    assert change["before"] == {"level": "registry", "share": 50.0}
    assert change["after"] == {"level": "registry", "share": 100.0}


def test_brand_history_lists_owner_changes(out):
    brands = {b["id"]: b for b in load(out, "brands")}
    assert brands["rich"]["history"] == [load(out, "changes")[0]]
    assert brands["dobryy"]["history"] == []


def test_private_label_by_retailer_manufacturer(out):
    brands = {b["id"]: b for b in load(out, "brands")}
    assert (brands["moya-tsena"]["kind"], brands["moya-tsena"]["private_label_of"]) == ("private_label", ["magnit"])
    assert (brands["dobryy"]["kind"], brands["dobryy"]["private_label_of"]) == ("maker", [])


def test_private_label_by_trademark_holder(con, settings):
    store.upsert_brand(con, "Красная цена", "juice")
    for inn, name in (("2310031475", "АО «Тандер»"), ("7700000005", "ООО «Сокозавод»")):
        store.upsert_org(con, store.Org(id=f"ru:{inn}", name=name, kind="ru", inn=inn, country="RU"))
    con.execute("INSERT INTO tm_registry(reg_no, actual, card_url, dataset_version, holder_inn) "
                "VALUES ('777', 1, 'https://www1.fips.ru/x', 'v', '2310031475')")
    add(con, "brand:krasnaya-tsena", "manufacturer", "org:ru:7700000005", "retailer", "magnit.ru", "k")
    add(con, "brand:krasnaya-tsena", "uses_trademark", "tm:777", "press", "news.example", "k")
    add(con, "tm:777", "holder", "org:ru:2310031475", "registry", "rospatent", "csv")
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    (brand,) = load(settings.export_dir, "brands")
    assert (brand["kind"], brand["private_label_of"]) == ("private_label", ["magnit"])


def test_trademark_status(out):
    marks = {t["id"]: t for t in load(out, "trademarks")}
    assert marks["tm:999001"]["status"] == "active"
    assert marks["tm:999002"]["status"] == "expired"  # в CSV действует, но срок истёк 2021-01-01
    assert export._tm_status({"actual": 0, "expiry_date": None}) == "expired"
    assert export._tm_status(None) is None


def test_org_slugs_in_export(out):
    slugs = {o["id"]: o["slug"] for o in load(out, "orgs")}
    assert slugs[MULTON] == "7701215046"
    assert slugs[AG] == "ch-che-000-000-001"
    assert slugs[HOLDINGS] == "nl-58229906"


def test_org_slug_rules_and_collisions():
    assert export.org_slug("org:nm:ZZ:кокакола") == "zz-kokakola"
    assert export.org_slug("org:lei:549300EFP3TNG7JGVE97") == "lei-549300efp3tng7jgve97"
    refs = ["org:xx:CH:CHE-1", "org:xx:CH:CHE.1", MULTON]
    slugs = export.org_slugs(refs)
    assert slugs[MULTON] == "7701215046"
    a, b = slugs["org:xx:CH:CHE-1"], slugs["org:xx:CH:CHE.1"]
    assert a != b and a.startswith("ch-che-1-") and b.startswith("ch-che-1-")
    assert export.org_slugs(reversed(refs)) == slugs


def test_dataset_brands_have_kind(out):
    text = (out / "dataset" / "brands.csv").read_text(encoding="utf-8")
    assert text.splitlines()[0].startswith("id,name,kind,")
    assert "moya-tsena,Моя цена,private_label," in text


def test_contract_version_and_org_top(out):
    assert load(out, "meta")["contract"] == export.CONTRACT == 10
    tops = {o["id"]: o["top"] for o in load(out, "orgs")}
    assert tops[MULTON] == AG and tops[AG] == AG and tops[TANDER] == MAGNIT


def test_org_of_retailer_is_marked(out):
    """Юрлицо сети из [retailers] конфига: по нему сайт собирает подборку «Марки сетей»."""
    retailers = {o["id"]: o["retailer"] for o in load(out, "orgs")}
    assert retailers[TANDER] == "magnit" and retailers[MULTON] is None


def test_data_date_is_last_change_not_build_time(con, settings, out):
    """Ночная сборка без изменений не сдвигает дату данных: сайт не переписывает страницы зря."""
    meta = load(out, "meta")
    assert meta["data_date"] == "2026-10-08" and meta["stale_days"] == settings.stale_days
    clock.set_now(clock.now() + dt.timedelta(days=3))
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    meta = load(out, "meta")
    assert meta["built_at"].startswith("2026-10-11") and meta["data_date"] == "2026-10-08"


def test_data_date_without_changes_is_first_build(con, settings):
    store.upsert_brand(con, "Пустой", "water")
    add(con, "brand:pustoy", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p")
    assert resolve.run(con, settings).status == "ok"
    clock.set_now(clock.now() + dt.timedelta(days=1))
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    assert load(settings.export_dir, "meta")["data_date"] == "2026-10-08"


def test_data_date_follows_the_shelf_crawl(con, settings, out):
    """Обход полки меняет доли без записи в журнале изменений: дата данных — не раньше последнего наблюдения полки."""
    assert load(out, "meta")["data_date"] == "2026-10-08"  # полку видели 2026-10-01: сборка с изменениями новее
    con.execute("UPDATE shelf_item SET observed_at = '2026-10-20T03:00:00+00:00' WHERE brand_id = 'dobryy'")
    export.run(con, settings)
    assert load(out, "meta")["data_date"] == "2026-10-20"


def test_manifest_does_not_change_with_nightly_build_without_changes(con, settings, out):
    """Паспорт датасета копируется на сайт (/data/manifest.json): ночная сборка на тех же данных его не меняет —
    build_id в нём — сборка, где данные последний раз менялись, а не последняя принятая."""
    path = out / "dataset" / "manifest.json"
    before = path.read_bytes()
    manifest = json.loads(before)
    assert manifest["build_id"] == 2 and manifest["shelf_date"] == "2026-10-01"
    assert manifest["chains_checked"] == {"from": "2026-10-01", "to": "2026-10-01"}
    clock.set_now(clock.now() + dt.timedelta(days=1))
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    assert load(out, "meta")["build_id"] == 3 and path.read_bytes() == before


def test_rechecked_at_comes_from_confirmed_checks(con, settings, out):
    claim = con.execute("SELECT id FROM claim WHERE subject = ? AND relation = 'owner' AND object = ?",
                        (MULTON, HOLDINGS)).fetchone()[0]
    con.executemany("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, ?, ?)",
                    [(claim, "2026-10-08T12:00:00+00:00", "confirmed"), (claim, "2026-10-09T12:00:00+00:00", "unavailable")])
    export.run(con, settings)
    edges = {(e["subject"], e["relation"], e["object"]): e for e in load(out, "edges")}
    assert edges[(MULTON, "owner", HOLDINGS)]["rechecked_at"] == "2026-10-08"
    assert edges[(AG, "chain_end", "end:public_company")]["rechecked_at"] is None


def test_brand_shelf_counts_items_by_category(con, settings, out):
    brands = {b["id"]: b for b in load(out, "brands")}
    assert brands["dobryy"]["shelf"] == {"juice": 3} and brands["moya-tsena"]["shelf"] == {"water": 2}
    store.upsert_brand(con, "Без полки", "water")
    add(con, "brand:bez-polki", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "bp")
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    assert {b["id"]: b for b in load(out, "brands")}["bez-polki"]["shelf"] == {}


def test_brand_shelf_counts_only_recently_seen_items(con, settings, out):
    """Строки shelf_item не удаляются: товар, которого нет на полке два обхода подряд, в долю полки не идёт
    (решение владельца 2026-10-12). Самое свежее наблюдение в выгрузке — 2026-10-01."""
    con.execute("UPDATE shelf_item SET observed_at = '2026-08-01T12:00:00+00:00' WHERE sku = 'dobryy-0'")  # 61 день
    con.execute("UPDATE shelf_item SET observed_at = '2026-08-25T12:00:00+00:00' WHERE sku = 'dobryy-1'")  # 37 дней
    con.execute("UPDATE shelf_item SET observed_at = '2026-08-01T12:00:00+00:00' WHERE brand_id = 'pustoy'")
    export.run(con, settings)
    brands = {b["id"]: b for b in load(out, "brands")}
    assert brands["dobryy"]["shelf"] == {"juice": 2} and brands["pustoy"]["shelf"] == {}
    assert load(out, "meta")["shelf_fresh_days"] == export.SHELF_FRESH_DAYS == 45


def test_brand_niches_are_where_its_fresh_items_stand(con, settings, out):
    """Ниша бренда у сайта одна с долями — где стоят его свежие товары. Ниши, где бренд только видели раньше,
    остаются бренду, у которого свежих товаров нет вовсе."""
    store.upsert_brand(con, "Добрый", "water")  # карточку видели и в воде, а строка товара — одна на SKU: сок
    con.execute("UPDATE shelf_item SET observed_at = '2026-08-01T12:00:00+00:00' WHERE brand_id = 'pustoy'")
    export.run(con, settings)
    brands = {b["id"]: b for b in load(out, "brands")}
    assert brands["dobryy"]["categories"] == ["juice"] and brands["dobryy"]["shelf"] == {"juice": 3}
    assert brands["pustoy"]["categories"] == ["water"] and brands["pustoy"]["shelf"] == {}
    assert {g["org"]: g for g in load(out, "groups")}[AG]["by_category"] == {"juice": ["dobryy", "rich"]}
    assert {c["id"]: c["brands"] for c in load(out, "categories")}["water"] == 2  # «Моя цена» и «Пустой»


def crawl(con, run_at: str, shop: str, category: str, products: int, reason: str | None = None) -> None:
    con.execute("INSERT INTO shelf_crawl(run_at, shop, category_id, path, pages, products, complete, reason) "
                "VALUES (?, ?, ?, ?, 2, ?, ?, ?)", (run_at, shop, category, f"x-{category}", products,
                                                    int(reason is None), reason))


def test_category_coverage_without_crawl_summaries(out):
    """База до итогов обхода: свежие товары и товары с группой считаются, данных обхода нет — сайт так и пишет."""
    meta, cats = load(out, "meta"), {c["id"]: c["coverage"] for c in load(out, "categories")}
    assert meta["shelf_date"] == "2026-10-01" and meta["data_date"] == "2026-10-08"  # полка и сборка — раздельно
    assert cats["juice"] == {"crawled_at": None, "shops": [], "partial": False, "full_at": None, "listed": None,
                             "listed_prev_full": None, "fresh_items": 4, "owned_items": 4}
    assert (cats["water"]["fresh_items"], cats["water"]["owned_items"]) == (4, 2)  # у «Пустого» группы нет
    assert cats["drinks"]["fresh_items"] == 10  # раздел — сумма его ниш


def test_category_coverage_from_crawl_summaries(con, settings, out):
    settings = replace(settings, magnit_shops=("992301", "996307"),
                       magnit_categories={"x-juice": "juice", "x-water": "water"})
    crawl(con, "2026-09-01T03:00:00+00:00", "992301", "juice", 10)
    crawl(con, "2026-09-01T03:00:00+00:00", "996307", "juice", 8)
    crawl(con, "2026-09-01T03:00:00+00:00", "992301", "water", 4)
    crawl(con, "2026-09-01T03:00:00+00:00", "996307", "water", 3)
    crawl(con, "2026-10-01T03:00:00+00:00", "992301", "juice", 12)
    crawl(con, "2026-10-01T03:00:00+00:00", "111111", "juice", 3, "page_error")  # магазин без подписи
    crawl(con, "2026-10-01T03:00:00+00:00", "992301", "water", 5)
    crawl(con, "2026-10-01T03:00:00+00:00", "996307", "water", 4)
    export.run(con, settings)
    cats = {c["id"]: c["coverage"] for c in load(out, "categories")}
    assert cats["juice"] == {
        "crawled_at": "2026-10-01", "partial": True, "full_at": "2026-09-01", "listed": 15, "listed_prev_full": 18,
        "shops": [{"code": "992301", "name": "Краснодар, Юг", "complete": True},
                  {"code": "996307", "name": "Самара, Поволжье", "complete": False},
                  {"code": "111111", "name": None, "complete": False}],
        "fresh_items": 4, "owned_items": 4}
    assert (cats["drinks"]["full_at"], cats["drinks"]["partial"], cats["drinks"]["listed"]) == ("2026-09-01", True, 24)
    assert (cats["water"]["full_at"], cats["water"]["listed_prev_full"]) == ("2026-10-01", 7)
    assert cats["tea-kvass"]["crawled_at"] is None
    crawl(con, "2026-10-05T03:00:00+00:00", "992301", "juice", 11)
    export.run(con, settings)
    cats = {c["id"]: c["coverage"] for c in load(out, "categories")}
    juice, water = cats["juice"], cats["water"]
    assert (juice["full_at"], juice["partial"], juice["listed"], juice["listed_prev_full"]) == ("2026-09-01", True, 11, 18)
    assert (water["crawled_at"], water["full_at"], water["partial"], water["listed"]) == ("2026-10-05", "2026-10-01", True, None)
    assert all(not shop["complete"] for shop in water["shops"])

    crawl(con, "2026-10-05T03:00:00+00:00", "996307", "juice", 7)
    export.run(con, settings)
    cats = {c["id"]: c["coverage"] for c in load(out, "categories")}
    juice = cats["juice"]
    assert (juice["full_at"], juice["partial"], juice["listed"], juice["listed_prev_full"]) == ("2026-10-05", False, 18, 18)
    assert cats["drinks"]["partial"] and cats["drinks"]["full_at"] == "2026-09-01"


def test_org_display_follows_rule_and_override(con, settings, out):
    import dataclasses

    orgs = {o["id"]: o for o in load(out, "orgs")}
    assert orgs[MULTON]["display"] == orgs[MULTON]["name"] == "ООО «Мултон Партнерс»"
    export.run(con, dataclasses.replace(settings, display_names={"ru:7701215046": "Мултон"}))
    assert {o["id"]: o for o in load(out, "orgs")}[MULTON]["display"] == "Мултон"
