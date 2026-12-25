import datetime as dt
import sqlite3

import pytest

from brands import clock, db, store
from brands.persons import find_leaks


def test_person_inn_cannot_reach_org_table(con):
    with pytest.raises(store.StoreError):
        store.ru_org_id("770000000001")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO org(id, name, kind, inn, updated_at) VALUES ('x', 'x', 'ru', '770000000001', 'now')")


def test_add_source_dedups_and_refreshes_retrieved_at(con):
    a = store.add_source(con, url="https://x.ru/a", kind="press", publisher="x.ru", content=b"text")
    clock.set_now(clock.now() + dt.timedelta(days=3))
    b = store.add_source(con, url="https://x.ru/a", kind="press", publisher="x.ru", content=b"text")
    c = store.add_source(con, url="https://x.ru/a", kind="press", publisher="x.ru", content=b"changed")
    assert a == b != c
    row = con.execute("SELECT retrieved_at FROM source WHERE id=?", (a,)).fetchone()
    assert row["retrieved_at"] == "2026-10-11T12:00:00+00:00"


def test_add_claim_is_idempotent(con):
    sid = store.add_source(con, url="u", kind="registry", publisher="egrul", content=b"c")
    kw = dict(subject="org:ru:7701215046", relation="owner", obj="org:xx:NL:58229906", source_id=sid, method="parser")
    assert store.add_claim(con, **kw) is not None
    assert store.add_claim(con, **kw) is None
    assert con.execute("SELECT COUNT(*) FROM claim").fetchone()[0] == 1


@pytest.mark.parametrize("kwargs", [
    dict(subject="org:ru:1", relation="owner", obj="person:1"),
    dict(subject="org:ru:1", relation="chain_end", obj="end:unknown_code"),
    dict(subject="org:ru:1", relation="owner", obj="end:persons"),
    dict(subject="org:ru:1", relation="owner", obj="org:ru:2", method="llm"),
    dict(subject="org:ru:1", relation="owner", obj="org:ru:2", share_exact=150.0),
])
def test_add_claim_rejects_invalid(con, kwargs):
    sid = store.add_source(con, url="u", kind="press", publisher="p", content=b"c")
    kwargs = {"method": "parser", **kwargs}
    with pytest.raises(store.StoreError):
        store.add_claim(con, source_id=sid, **kwargs)


def test_upsert_brand_aliases_and_slug(con):
    rich = store.upsert_brand(con, "Рич", "juice")
    assert rich == "rich"
    assert store.upsert_brand(con, "RICH", "soda") == "rich"
    cats = [r[0] for r in con.execute("SELECT category_id FROM brand_category WHERE brand_id='rich' ORDER BY 1")]
    assert cats == ["juice", "soda"]
    assert store.upsert_brand(con, "Добрый", "juice") == "dobryy"


def test_slug_collision_gets_category_suffix(con):
    con.execute("INSERT INTO brand(id, name, norm, created_at) VALUES ('test', 'Другой', 'other', 'now')")
    assert store.upsert_brand(con, "Test!", "water") == "test-water"


def test_upsert_org_keeps_known_fields(con):
    org = store.Org(id=store.ru_org_id("7701215046"), name="ООО Мултон Партнерс", kind="ru", inn="7701215046",
                    ogrn="1000000000001")
    store.upsert_org(con, org)
    store.upsert_org(con, store.Org(id=org.id, name="ООО «МУЛТОН ПАРТНЕРС»", kind="ru", inn="7701215046"))
    row = con.execute("SELECT name, ogrn FROM org WHERE id=?", (org.id,)).fetchone()
    assert row["ogrn"] == "1000000000001" and row["name"] == "ООО «МУЛТОН ПАРТНЕРС»"


def test_upsert_org_without_status_keeps_liquidated(con):
    # учредитель из чужой выписки или производитель с этикетки статуса не знают — ликвидация остаётся
    oid = store.upsert_org(con, store.Org(id="ru:7724942489", name="ООО «Мултон»", kind="ru", inn="7724942489"))
    status = lambda: con.execute("SELECT status FROM org WHERE id = ?", (oid,)).fetchone()[0]  # noqa: E731
    assert status() == "active"
    store.upsert_org(con, store.Org(id=oid, name="ООО «Мултон»", kind="ru", inn="7724942489", status="liquidated"))
    store.upsert_org(con, store.Org(id=oid, name="ООО «Мултон»", kind="ru", inn="7724942489"))
    assert status() == "liquidated"
    store.upsert_org(con, store.Org(id=oid, name="ООО «Мултон»", kind="ru", inn="7724942489", status="active"))
    assert status() == "active"


def test_foreign_ids_and_lookup_by_name(con):
    assert store.foreign_org_id(country="NL", reg_no="5822 9906") == "xx:NL:58229906"
    assert store.foreign_org_id(country=None, name="Coca-Cola HBC AG") == "nm:ZZ:cocacolahbcag"
    oid = store.upsert_org(con, store.Org(id="xx:CH:CHE1", name="Кока-Кола ЭйчБиСи АГ", name_en="Coca-Cola HBC AG",
                                          kind="foreign", country="CH"))
    assert store.find_org_by_name(con, "COCA-COLA HBC AG", "CH") == oid
    assert store.find_org_by_name(con, "Coca-Cola HBC AG", "NL") is None


def test_meta_and_step_journal(con):
    store.meta_set(con, "k", "v1")
    store.meta_set(con, "k", "v2")
    assert store.meta_get(con, "k") == "v2"
    run_id = store.start_step(con, "shelf")
    store.finish_step(con, run_id, "partial", "лимит")
    row = con.execute("SELECT status, message FROM step_run WHERE id=?", (run_id,)).fetchone()
    assert tuple(row) == ("partial", "лимит")


def test_dump_text_sees_all_tables(con):
    store.meta_set(con, "secret", "ИВАНОВ ИВАН")
    assert find_leaks(db.dump_text(con), forbidden=["Иванов Иван"]) == ["иванов иван"]


def test_save_copy(settings):
    path = store.save_copy(settings.cache_dir, b"page")
    assert path.read_bytes() == b"page"


def test_girbo_check_appears_in_a_database_made_before_stage_2b(tmp_path):
    # миграций в проекте нет: таблица этапа 2Б должна появиться в боевой базе сама, через CREATE TABLE IF NOT EXISTS
    from brands import db

    path = tmp_path / "old.sqlite"
    con = db.connect(path)
    con.execute("DROP TABLE girbo_check")
    con.close()
    con = db.connect(path)
    cols = [r["name"] for r in con.execute("PRAGMA table_info(girbo_check)")]
    con.close()
    assert cols == ["org_id", "checked_at", "period", "correction_id", "outcome", "failures", "error"]


def on_shelf(con, sku: str, brand: str, maker: str = "org:xx:US:88529", category: str = "water") -> str:
    """Товар бренда, как после шагов shelf и manufacturers: строка полки и два утверждения с карточки."""
    brand_id = store.upsert_brand(con, brand, category)
    sid = store.add_source(con, url=f"https://magnit.ru/product/{sku}", kind="retailer", publisher="magnit.ru",
                           content=sku.encode())
    con.execute("INSERT INTO shelf_item(retailer, sku, name, brand_raw, category_id, url, source_id, brand_id, "
                "observed_at) VALUES ('magnit', ?, 'Товар', ?, ?, ?, ?, ?, 't')",
                (sku, brand, category, f"https://magnit.ru/product/{sku}", sid, brand_id))
    store.add_claim(con, subject=f"brand:{brand_id}", relation="sold_in", obj="retailer:magnit", source_id=sid,
                    method="parser")
    store.add_claim(con, subject=f"brand:{brand_id}", relation="manufacturer", obj=maker, source_id=sid,
                    method="parser")
    return brand_id


def brand_rows(con) -> list[tuple]:
    return [tuple(r) for r in con.execute("SELECT id, name FROM brand ORDER BY id")]


def test_two_spellings_of_one_brand_are_merged(con):
    # каталог «Магнита» пишет марку как «Bonaaqua» и как «BonAqua»: было два бренда, две страницы и две марки
    # в строке владельца
    assert (on_shelf(con, "1", "Bonaaqua"), on_shelf(con, "2", "BonAqua")) == ("bonaaqua", "bonaqua")
    store.upsert_brand(con, "Bonaaqua", "soda")
    assert store.merge_brand_variants(con, {"bonaaqua": "BonAqua"}) == ["bonaaqua"]
    assert brand_rows(con) == [("bonaqua", "BonAqua")]
    assert {r[0] for r in con.execute("SELECT brand_id FROM shelf_item")} == {"bonaqua"}
    assert {r[0] for r in con.execute("SELECT subject FROM claim")} == {"brand:bonaqua"}
    assert con.execute("SELECT COUNT(*) FROM claim").fetchone()[0] == 4
    assert [r[0] for r in con.execute("SELECT category_id FROM brand_category ORDER BY 1")] == ["soda", "water"]
    assert dict(con.execute("SELECT alias_norm, brand_id FROM brand_alias")) == {"bonaaqua": "bonaqua",
                                                                                "bonaqua": "bonaqua"}
    assert store.upsert_brand(con, "Bonaaqua", "water") == "bonaqua"  # новая карточка с вариантом — тому же бренду
    assert store.merge_brand_variants(con, {"bonaaqua": "BonAqua"}) == []


def test_misspelled_brand_moves_to_the_right_name(con):
    # «Peyroglyph» в поле «Бренд» — опечатка каталога (в названии товара «Petroglyph»): бренда с верным
    # написанием ещё нет — он заводится, товары и утверждения переходят к нему
    on_shelf(con, "1", "Peyroglyph")
    assert store.merge_brand_variants(con, {"peyroglyph": "Petroglyph"}) == ["peyroglyph"]
    assert brand_rows(con) == [("petroglyph", "Petroglyph")]
    assert {r[0] for r in con.execute("SELECT brand_id FROM shelf_item")} == {"petroglyph"}
    assert {r[0] for r in con.execute("SELECT subject FROM claim")} == {"brand:petroglyph"}
    assert set(dict(con.execute("SELECT alias_norm, brand_id FROM brand_alias")).items()) == {
        ("peyroglyph", "petroglyph"), ("petroglyph", "petroglyph")}


def test_variant_only_named_in_config_gets_its_alias_or_waits(con):
    assert store.merge_brand_variants(con, {"bonaaqua": "BonAqua"}) == []  # ни варианта, ни бренда ещё не видели
    assert brand_rows(con) == []
    on_shelf(con, "2", "BonAqua")
    assert store.merge_brand_variants(con, {"bonaaqua": "BonAqua"}) == []  # сливать нечего — только запомнить вариант
    assert store.upsert_brand(con, "Bonaaqua", "water") == "bonaqua"


def test_checked_claim_repeated_by_both_spellings_does_not_block_the_merge(con):
    # одно и то же утверждение одного источника у обоих написаний: остаётся утверждение бренда, строка перепроверки
    # дубля уходит вместе с дублем
    on_shelf(con, "1", "Bonaaqua")
    on_shelf(con, "2", "BonAqua")
    sid = con.execute("SELECT source_id FROM shelf_item WHERE sku = '1'").fetchone()[0]
    store.add_claim(con, subject="brand:bonaqua", relation="sold_in", obj="retailer:magnit", source_id=sid,
                    method="parser")
    twin = con.execute("SELECT id FROM claim WHERE subject = 'brand:bonaaqua' AND relation = 'sold_in'").fetchone()[0]
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, 't', 'confirmed')", (twin,))
    assert store.merge_brand_variants(con, {"bonaaqua": "BonAqua"}) == ["bonaaqua"]
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'brand:bonaaqua'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM claim").fetchone()[0] == 4


LACTALIS, BETAFARMA = "org:ru:5017044478", "org:xx:IT:05945370152"
PRESIDENT = {"president": frozenset({"hygiene"})}


def test_namesake_section_moves_to_its_own_brand(con, settings):
    # President: сыр Lactalis — одна марка, зубная паста PresiDENT в гигиене — другая; сыр «Чечил» стоит в снеках и
    # остаётся у прежнего бренда
    for sku, category, maker in (("1", "cheese", LACTALIS), ("2", "salty-snacks", LACTALIS),
                                 ("3", "personal-hygiene", BETAFARMA), ("4", "personal-hygiene", BETAFARMA)):
        on_shelf(con, sku, "President", maker, category)
    created = con.execute("SELECT created_at FROM brand").fetchone()[0]
    clock.set_now(clock.now() + dt.timedelta(days=5))
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == [("president", "president-hygiene")]
    assert [tuple(r) for r in con.execute("SELECT id, name, created_at FROM brand ORDER BY id")] == [
        ("president", "President", created), ("president-hygiene", "President", created)]
    assert dict(con.execute("SELECT sku, brand_id FROM shelf_item")) == {
        "1": "president", "2": "president", "3": "president-hygiene", "4": "president-hygiene"}
    claims = {tuple(r) for r in con.execute("SELECT subject, relation, object FROM claim")}
    assert claims == {("brand:president", "sold_in", "retailer:magnit"), ("brand:president", "manufacturer", LACTALIS),
                      ("brand:president-hygiene", "sold_in", "retailer:magnit"),
                      ("brand:president-hygiene", "manufacturer", BETAFARMA)}
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'brand:president-hygiene'").fetchone()[0] == 4
    assert {tuple(r) for r in con.execute("SELECT brand_id, category_id FROM brand_category")} == {
        ("president", "cheese"), ("president", "salty-snacks"), ("president-hygiene", "personal-hygiene")}
    assert dict(con.execute("SELECT alias_norm, brand_id FROM brand_alias")) == {
        "president": "president", "president@hygiene": "president-hygiene"}
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == []  # повторная сборка ничего не трогает
    # новая карточка гигиены идёт отделённому бренду сразу
    assert store.upsert_brand(con, "PRESIDENT", "personal-hygiene", section="hygiene") == "president-hygiene"


def test_namesake_split_drops_claim_the_new_brand_already_has(con, settings):
    on_shelf(con, "1", "President", LACTALIS, "cheese")
    on_shelf(con, "3", "President", BETAFARMA, "personal-hygiene")
    # то же утверждение того же источника уже у отделённого бренда, у дубля — перепроверка
    new = store.upsert_brand(con, "President", "personal-hygiene", section="hygiene")
    sid = con.execute("SELECT source_id FROM shelf_item WHERE sku = '3'").fetchone()[0]
    store.add_claim(con, subject=f"brand:{new}", relation="sold_in", obj="retailer:magnit", source_id=sid,
                    method="parser")
    twin = con.execute("SELECT id FROM claim WHERE subject = 'brand:president' AND relation = 'sold_in' "
                       "AND source_id = ?", (sid,)).fetchone()[0]
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, 't', 'confirmed')", (twin,))
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == [("president", "president-hygiene")]
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'brand:president' AND source_id = ?",
                       (sid,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM claim_check").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'brand:president-hygiene'").fetchone()[0] == 2


def reread(con, sku: str, brand_id: str, content: bytes) -> int:
    """Карточку sku перечитали: новая версия страницы (источник с тем же адресом), строка полки и утверждение sold_in
    — у бренда brand_id."""
    sid = store.add_source(con, url=f"https://magnit.ru/product/{sku}", kind="retailer", publisher="magnit.ru",
                           content=content)
    con.execute("UPDATE shelf_item SET brand_id = ?, source_id = ? WHERE sku = ?", (brand_id, sid, sku))
    store.add_claim(con, subject=f"brand:{brand_id}", relation="sold_in", obj="retailer:magnit", source_id=sid,
                    method="parser")
    return sid


def test_namesake_split_takes_claims_of_every_version_of_the_card(con, settings):
    # карточку зубной пасты прочитали дважды ещё до записи в конфиг: утверждения обеих версий — с её страниц
    on_shelf(con, "1", "President", LACTALIS, "cheese")
    on_shelf(con, "3", "President", BETAFARMA, "personal-hygiene")
    reread(con, "3", "president", b"3, price 2")
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == [("president", "president-hygiene")]
    assert {tuple(r) for r in con.execute(
        "SELECT c.subject, s.url FROM claim c JOIN source s ON s.id = c.source_id")} == {
        ("brand:president", "https://magnit.ru/product/1"), ("brand:president-hygiene", "https://magnit.ru/product/3")}


def test_namesake_card_read_before_the_split_still_moves_its_claims_and_niche(con, settings):
    # карточку прочитали уже с записью в конфиге (shelf или recheck), а сборки ещё не было: товар у тёзки, а
    # утверждения прежних версий карточки и ниша раздела — у прежнего бренда
    on_shelf(con, "1", "President", LACTALIS, "cheese")
    on_shelf(con, "3", "President", BETAFARMA, "personal-hygiene")
    new = store.upsert_brand(con, "President", "personal-hygiene", section="hygiene")
    reread(con, "3", new, b"3, price 2")
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == [("president", "president-hygiene")]
    assert {tuple(r) for r in con.execute("SELECT subject, relation, object FROM claim WHERE subject = 'brand:president'")} == {
        ("brand:president", "sold_in", "retailer:magnit"), ("brand:president", "manufacturer", LACTALIS)}
    assert {tuple(r) for r in con.execute("SELECT brand_id, category_id FROM brand_category")} == {
        ("president", "cheese"), ("president-hygiene", "personal-hygiene")}
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == []


def test_namesake_without_items_in_its_section_changes_nothing(con, settings):
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == []  # бренда ещё нет
    on_shelf(con, "1", "President", LACTALIS, "cheese")
    assert store.split_namesakes(con, PRESIDENT, settings.section_of) == []  # товаров в гигиене нет
    assert brand_rows(con) == [("president", "President")]
    assert store.namesake_key("president", None) == "president"
    assert store.namesake_key("president", "hygiene") == "president@hygiene"


def test_seed_writes_only_when_categories_differ(con, settings):
    # справочник уже совпадает с конфигом: читающая команда (owner-pages-queue, girbo-notes) не открывает запись
    before = con.total_changes
    db.seed(con, settings)
    assert con.total_changes == before
    con.execute("UPDATE category SET name = 'старое' WHERE id = 'juice'")
    db.seed(con, settings)
    assert con.execute("SELECT name FROM category WHERE id = 'juice'").fetchone()[0] == settings.categories["juice"].name


def test_store_blocks_personal_details(con):
    for name in ["ИП Тест Фудс", "Foods 123456789012"]:
        with pytest.raises(store.StoreError):
            store.upsert_org(con, store.Org(id="xx:KZ:1", kind="foreign", name=name))
        with pytest.raises(store.StoreError):
            store.add_claim(con, subject="org:a", relation="owner", obj="org:b", method="parser", source_id=1, quote=name)


def test_split_does_not_restore_a_refuted_declaration(con, settings):
    from samples import declare_pair, shelf_pair

    brand = shelf_pair(con, "President", "Завод", "personal-hygiene")
    declare_pair(con, brand, "Завод", "5000000002", org_id="ru:5000000002")
    sid = con.execute("SELECT source_id FROM maker_check").fetchone()[0]
    cid = store.add_claim(con, subject=f"brand:{brand}", relation="manufacturer", obj="org:ru:5000000002",
                          method="parser", source_id=sid)
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, ?, 'refuted')", (cid, clock.now_iso()))
    con.execute("INSERT INTO declaration_match VALUES ('president','завод','exact')")
    store.split_namesakes(con, PRESIDENT, settings.section_of)
    assert not con.execute("SELECT 1 FROM claim WHERE subject='brand:president-hygiene' AND source_id=?", (sid,)).fetchone()
    assert [r[0] for r in con.execute("SELECT brand_id FROM declaration_match")] == ["president-hygiene"]


def test_merge_keeps_the_direct_match_instead_of_a_self_transfer(con):
    from samples import declare_pair, shelf_pair

    for name, result, kind in [("Bonaaqua", "new", "exact"), ("BonAqua", "new_section", "skeleton")]:
        brand = shelf_pair(con, name, "Завод", "water")
        declare_pair(con, brand, "Завод", "5000000002", outcome=result, org_id="ru:5000000002")
        con.execute("INSERT INTO declaration_match VALUES (?, 'завод', ?)", (brand, kind))
    con.execute("INSERT INTO declaration_transfer SELECT brand_id, name_norm, 'bonaaqua', 'drinks', decl_no, "
                "source_id, '[]' FROM maker_check WHERE outcome='new_section'")
    store.merge_brand_variants(con, {"bonaaqua": "BonAqua"})
    assert not con.execute("SELECT * FROM declaration_transfer").fetchone()
    assert [tuple(r) for r in con.execute("SELECT * FROM declaration_match")] == [("bonaqua", "завод", "exact")]
