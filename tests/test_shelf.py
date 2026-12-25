import dataclasses
import re
from pathlib import Path

import httpx
import pytest

from brands import cli, db, store
from brands.http import Http
from brands.persons import find_leaks
from brands.sources import magnit
from brands.steps import shelf
from fakes import mock_http
from samples import MAGNIT_CAT, PERSON_STRINGS, magnit_catalog, magnit_category_html, magnit_product_html, magnit_routes
from test_magnit import REVIEWER, card_with_reviews

INDIVIDUAL = "индивидуальный предприниматель"
_HTML = "text/html; charset=utf-8"


def review_routes() -> dict:
    return {MAGNIT_CAT: (200, magnit_category_html(["/product/1-moy"]).encode(), _HTML),
            "https://magnit.ru/product/1-moy": (200, card_with_reviews(), _HTML)}


def cache_bodies(tmp_path) -> list[bytes]:
    return [p.read_bytes() for p in (tmp_path / "cache" / "http").rglob("*.body")]


def test_card_cache_keeps_no_reviewer_names_and_same_source(con, settings, tmp_path):
    settings = magnit_catalog(settings)
    http = mock_http(tmp_path, review_routes())
    assert shelf.run(con, http, settings)["products"] == 1
    assert cache_bodies(tmp_path) and not any(REVIEWER.encode() in b for b in cache_bodies(tmp_path))
    shelf.run(con, http, settings)  # карточка из кеша
    counts = {"products": 0, "skipped": 0, "brands_new": 0}
    shelf.read_product(con, http, settings, settings.magnit_shops[0], "/product/1-moy", "juice", counts,
                       max_age_days=0)  # перепроверка: карточка заново, мимо кеша
    assert counts["products"] == 1
    assert con.execute("SELECT COUNT(*) FROM source").fetchone()[0] == 1  # тело одно и то же — sha256 тоже
    assert find_leaks(db.dump_text(con), [REVIEWER]) == []


def test_scrub_cache_rewrites_old_magnit_cards(settings, tmp_path, capsys):
    raw = mock_http(tmp_path, {**review_routes(), "https://example.com/": (200, f"{REVIEWER}".encode(), _HTML)})
    card_url = magnit.product_url("/product/1-moy", shop="1", shop_type="t")
    raw.get(card_url, max_age_days=25)  # кеш, записанный до фильтра: карточка целиком
    raw.get("https://example.com/", max_age_days=25)  # не карточка magnit.ru — не трогается
    assert sum(REVIEWER.encode() in b for b in cache_bodies(tmp_path)) == 2
    assert cli.main(["scrub-cache"]) == 0
    out = capsys.readouterr().out
    assert "files=2 cards=1 rewritten=1" in out and "leaks=0" in out
    assert sum(REVIEWER.encode() in b for b in cache_bodies(tmp_path)) == 1
    card = mock_http(tmp_path, {}).get(card_url, max_age_days=25, keep=magnit.product_only)
    assert card.from_cache and magnit.parse_product(card.text()).brand == "Мой"
    assert cli.main(["scrub-cache"]) == 0  # повторный запуск ничего не переписывает
    assert "files=2 cards=1 rewritten=0" in capsys.readouterr().out


def test_scrub_cache_reports_person_inn_left_in_cache(settings, tmp_path, capsys):
    mock_http(tmp_path, {"https://example.com/": (200, b"inn 770000000001", _HTML)}).get(
        "https://example.com/", max_age_days=25)
    assert cli.main(["scrub-cache"]) == 1
    out = capsys.readouterr().out
    assert "leaks=1" in out and "https://example.com/" in out and "770000000001" not in out


@pytest.mark.parametrize("meta", ['{broken', '{}', '[]', '{"url": 123}', '{"url": null}'])
def test_scrub_cache_continues_past_invalid_metadata(settings, tmp_path, capsys, meta):
    raw = mock_http(tmp_path, review_routes())
    raw.get(magnit.product_url("/product/1-moy", shop="1", shop_type="t"), max_age_days=25)
    broken = settings.cache_dir / "http" / "000-broken.json"
    broken.write_text(meta, encoding="utf-8")
    broken.with_suffix(".body").write_bytes(b"preserved")
    assert cli.main(["scrub-cache"]) == 1
    captured = capsys.readouterr()
    assert str(broken) in captured.err and "{broken" not in captured.err
    assert "cards=1 rewritten=1" in captured.out and "errors=1" in captured.out
    assert broken.with_suffix(".body").read_bytes() == b"preserved"


def test_individual_entrepreneur_name_is_not_stored(con, settings, tmp_path):
    routes = magnit_routes({"/product/5-kvas": dict(sku="5", name="Квас", brand="Деревенский",
                                                     manufacturer="ИП Сидоров Сидор Сидорович")})
    assert shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))["products"] == 1
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []
    assert tuple(con.execute("SELECT manufacturer_raw, manufacturer_norm FROM shelf_item").fetchone()) == (INDIVIDUAL,
                                                                                                          None)
    assert con.execute("SELECT COUNT(*) FROM manufacturer_name").fetchone()[0] == 0


def test_blocked_category_counts_as_source_error(con, settings, tmp_path):
    counts = shelf.run(con, mock_http(tmp_path, {}), settings)  # каждая категория отвечает 404
    assert counts["errors"] == len(settings.magnit_categories) * len(settings.magnit_shops)
    assert counts["products"] == 0


def test_generic_names_in_other_word_order_are_skipped(con, settings, tmp_path):
    routes = magnit_routes({"/product/8-a": dict(sku="8", name="Вода", brand="Вода минеральная"),
                            "/product/9-b": dict(sku="9", name="Напиток", brand="Напиток газированный"),
                            "/product/10-c": dict(sku="10", name="Квас", brand="Квас хлебный")})
    counts = shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))
    assert counts["products"] == 0 and counts["skipped"] == 3


def test_brand_without_letters_is_skipped_not_fatal(con, settings, tmp_path):
    routes = magnit_routes({"/product/7-x": dict(sku="7", name="Напиток", brand="!!!", manufacturer="Завод"),
                            "/product/1-moy": dict(sku="1", name="Нектар Мой", brand="Мой")})
    counts = shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))
    assert counts["products"] == 1 and counts["skipped"] == 1


def test_entrepreneur_rows_from_earlier_runs_are_cleaned(con, settings, tmp_path):
    brand = store.upsert_brand(con, "Деревенский", "water")
    sid = store.add_source(con, url="https://magnit.ru/product/5-kvas", kind="retailer", publisher="magnit.ru",
                           content=b"x")
    con.execute("INSERT INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, "
                "category_id, url, source_id, brand_id, observed_at) VALUES ('magnit', '5', 'Квас', 'Деревенский', "
                "'ИП Сидоров Сидор', 'ип сидоров сидор', 'water', 'u', ?, ?, 't')", (sid, brand))
    con.execute("INSERT INTO manufacturer_name(name_norm, raw_name) VALUES ('ип сидоров сидор', 'ИП Сидоров Сидор')")
    shelf.run(con, mock_http(tmp_path, {}), magnit_catalog(settings))
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []
    assert con.execute("SELECT manufacturer_raw FROM shelf_item").fetchone()[0] == INDIVIDUAL


def test_shelf_collects_brands_and_skips_generic(con, settings, tmp_path):
    counts = shelf.run(con, mock_http(tmp_path, magnit_routes()), magnit_catalog(settings))
    assert counts["products"] == 1 and counts["skipped"] == 1 and counts["brands_new"] == 1
    assert [r[0] for r in con.execute("SELECT id FROM brand")] == ["moy"]
    item = con.execute("SELECT * FROM shelf_item").fetchone()
    assert item["manufacturer_norm"] == "сады придонья" and item["category_id"] == "juice"
    status = con.execute("SELECT status FROM manufacturer_name WHERE name_norm = 'сады придонья'").fetchone()[0]
    assert status == "pending"
    claim = con.execute("SELECT c.relation, c.object, s.kind FROM claim c JOIN source s ON s.id = c.source_id")
    assert [tuple(r) for r in claim] == [("sold_in", "retailer:magnit", "retailer")]


def test_spelling_variant_from_config_goes_to_its_brand(con, settings, tmp_path):
    # [brand_variants]: «Bonaaqua» — то же, что «BonAqua»; написание карточки остаётся в brand_raw
    routes = magnit_routes({"/product/1-a": dict(sku="1", name="Вода 0,5 л", brand="Bonaaqua"),
                            "/product/2-b": dict(sku="2", name="Вода 1 л", brand="BonAqua")})
    counts = shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))
    assert counts["products"] == 2 and counts["brands_new"] == 1
    assert [tuple(r) for r in con.execute("SELECT id, name FROM brand")] == [("bonaqua", "BonAqua")]
    assert [tuple(r) for r in con.execute("SELECT brand_raw, brand_id FROM shelf_item ORDER BY sku")] == [
        ("Bonaaqua", "bonaqua"), ("BonAqua", "bonaqua")]


def test_namesake_in_listed_section_gets_its_own_brand(con, settings, tmp_path):
    # тёзки ([brand_namesakes]): «Мой» в напитках — другая марка, чем «Мой» в сырах
    split = dataclasses.replace(magnit_catalog(settings, "cheese"), brand_namesakes={"moy": frozenset({"drinks"})})
    routes = magnit_routes({"/product/1-moy": dict(sku="1", name="Нектар Мой", brand="Мой",
                                                   manufacturer="Сады Придонья")})
    cheese = magnit.category_url("63991-testmmsyry", shop="992301", shop_type="dostavka", page=1)
    routes[cheese] = (200, magnit_category_html(["/product/5-syr"]).encode(), _HTML)
    routes["https://magnit.ru/product/5-syr"] = (200, magnit_product_html(
        path="/product/5-syr", sku="5", name="Сыр Мой", brand="Мой", manufacturer="Сырзавод").encode(), _HTML)
    counts = shelf.run(con, mock_http(tmp_path, routes), split)
    assert counts["products"] == 2 and counts["brands_new"] == 2
    assert dict(con.execute("SELECT sku, brand_id FROM shelf_item")) == {"1": "moy-drinks", "5": "moy"}
    assert [tuple(r) for r in con.execute("SELECT id, name FROM brand ORDER BY id")] == [
        ("moy", "Мой"), ("moy-drinks", "Мой")]
    assert dict(con.execute("SELECT alias_norm, brand_id FROM brand_alias")) == {"moy@drinks": "moy-drinks",
                                                                                "moy": "moy"}
    assert shelf.run(con, mock_http(tmp_path, routes), split)["brands_new"] == 0


def test_spelling_variant_of_a_namesake_goes_to_the_namesake_brand(con, settings, tmp_path):
    # вариант написания заменяется раньше: «Bonaaqua» в напитках — тёзка BonAqua этого раздела
    split = dataclasses.replace(magnit_catalog(settings), brand_namesakes={"bonaqua": frozenset({"drinks"})})
    routes = magnit_routes({"/product/1-a": dict(sku="1", name="Вода 0,5 л", brand="Bonaaqua")})
    shelf.run(con, mock_http(tmp_path, routes), split)
    assert [tuple(r) for r in con.execute("SELECT id, name FROM brand")] == [("bonaqua-drinks", "BonAqua")]


def test_shelf_rerun_is_idempotent(con, settings, tmp_path):
    settings = magnit_catalog(settings)
    http = mock_http(tmp_path, magnit_routes())
    shelf.run(con, http, settings)
    counts = shelf.run(con, http, settings)
    assert counts["brands_new"] == 0
    assert con.execute("SELECT COUNT(*) FROM claim").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM shelf_item").fetchone()[0] == 1


def test_card_read_for_one_shop_is_not_fetched_again_for_another(con, settings, tmp_path):
    two = dataclasses.replace(settings, magnit_shops=("992301", "111111"))
    routes = magnit_routes()
    routes[MAGNIT_CAT.replace("992301", "111111")] = (
        200, magnit_category_html(["/product/1-moy", "/product/2-voda"], shop="111111").encode(), _HTML)
    counts = shelf.run(con, mock_http(tmp_path, routes), two)
    assert counts["products"] == 1 and counts["skipped"] == 1  # без пропуска — 2 и 2: карточки по второму shopCode
    # страницы категорий — по каждому магазину: категория с товарами — две страницы (вторая без новых), остальные — 404
    assert counts["pages"] == 2 * (len(settings.magnit_categories) + 1)


def test_shop_is_chosen_by_cookie_not_by_address(con, settings, tmp_path):
    # magnit.ru (проверено 2026-10-10): каталог магазина — по cookie shopCode, параметр shopCode в адресе не влияет;
    # без cookie — магазин по умолчанию 992301
    shelves = {"992301": ["/product/1-moy"], "111111": ["/product/3-dobryy"]}
    cards = {"/product/1-moy": dict(sku="1", name="Нектар Мой", brand="Мой", manufacturer="Сады Придонья"),
             "/product/3-dobryy": dict(sku="3", name="Сок Добрый", brand="Добрый", manufacturer="Мултон")}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/catalog/63797-") and "page" not in request.url.params:
            cookie = re.search(r"shopCode=%22(\d+)%22", request.headers.get("cookie", ""))
            shop = cookie.group(1) if cookie else "992301"
            return httpx.Response(200, text=magnit_category_html(shelves[shop], shop=shop),
                                  headers={"content-type": _HTML})
        if request.url.path in cards:
            html = magnit_product_html(path=request.url.path, **cards[request.url.path])
            return httpx.Response(200, text=html, headers={"content-type": _HTML})
        return httpx.Response(404)

    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    two = dataclasses.replace(settings, magnit_shops=("992301", "111111"))
    assert shelf.run(con, http, two)["products"] == 2
    assert [r[0] for r in con.execute("SELECT id FROM brand ORDER BY id")] == ["dobryy", "moy"]


def test_catalog_of_another_shop_is_a_source_error(con, settings, tmp_path):
    # cookie не сработала (редирект её сбросил, сайт сменил механизм, в кеше страница, скачанная без cookie):
    # magnit.ru молча отдаёт каталог магазина по умолчанию — полка тихо свелась бы к одному магазину
    settings = magnit_catalog(settings)
    samara = dataclasses.replace(settings, magnit_shops=("996307",))
    routes = magnit_routes()  # страница каталога магазина 992301
    routes[MAGNIT_CAT.replace("992301", "996307")] = routes[MAGNIT_CAT]
    counts = shelf.run(con, mock_http(tmp_path, routes), samara)
    assert counts["products"] == 0 and counts["errors"] == 1
    from brands import problems
    assert "shop_mismatch" in problems.load(settings)["source:shelf"]["what"]
    shelf.run(con, mock_http(tmp_path, magnit_routes()), settings)
    assert "source:shelf" not in problems.load(settings)


def test_product_in_two_categories_keeps_both(con, settings, tmp_path):
    routes = magnit_routes()
    other = magnit.category_url("63799-testmmkholodnyy_chay_i_kvas", shop="992301", shop_type="dostavka", page=1)
    routes[other] = routes[MAGNIT_CAT]
    shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings, "tea-kvass"))
    cats = [r[0] for r in con.execute("SELECT category_id FROM brand_category WHERE brand_id = 'moy' ORDER BY 1")]
    assert cats == ["juice", "tea-kvass"]


def crawl_rows(con) -> dict[tuple[str, str], tuple]:
    return {(r["shop"], r["category_id"]): (r["pages"], r["products"], r["complete"], r["reason"])
            for r in con.execute("SELECT * FROM shelf_crawl")}


def test_crawl_summary_per_shop_and_category(con, settings, tmp_path):
    """Итоги обхода: строка на магазин и категорию за прогон — без них частичный обход не отличить от смены полки."""
    two = dataclasses.replace(settings, magnit_shops=("992301", "111111"))
    shelf.run(con, mock_http(tmp_path, magnit_routes()), two)
    rows = crawl_rows(con)
    assert len(rows) == 2 * len(settings.magnit_categories)
    # соки в 992301 дочитаны: вторая страница без новых товаров
    assert rows[("992301", "juice")] == (2, 2, 1, None)
    assert rows[("992301", "water")] == (1, 0, 0, "first_page_error")  # 404
    assert rows[("111111", "juice")] == (1, 0, 0, "first_page_error")
    assert {r[0] for r in con.execute("SELECT DISTINCT run_at FROM shelf_crawl")} == {"2026-10-08T12:00:00+00:00"}
    shelf.run(con, mock_http(tmp_path, magnit_routes()), two)  # история копится, строки не перезаписываются
    assert con.execute("SELECT COUNT(*) FROM shelf_crawl").fetchone()[0] == 4 * len(settings.magnit_categories)


def test_crawl_summary_names_why_it_is_incomplete(con, settings, tmp_path):
    settings = magnit_catalog(settings)
    one = dataclasses.replace(settings, magnit_max_pages=1)
    shelf.run(con, mock_http(tmp_path, magnit_routes()), one)
    assert crawl_rows(con)[("992301", "juice")] == (1, 2, 0, "max_pages")  # страницы кончились раньше товаров
    con.execute("DELETE FROM shelf_crawl")
    routes = magnit_routes()
    routes[MAGNIT_CAT + "&page=2"] = (404, b"", _HTML)  # первая страница есть, вторая не открылась
    shelf.run(con, mock_http(tmp_path / "b", routes), dataclasses.replace(one, magnit_max_pages=40))
    assert crawl_rows(con)[("992301", "juice")] == (2, 2, 0, "page_error")
    con.execute("DELETE FROM shelf_crawl")
    samara = dataclasses.replace(settings, magnit_shops=("996307",))
    routes = magnit_routes()
    routes[MAGNIT_CAT.replace("992301", "996307")] = routes[MAGNIT_CAT]  # каталог другого магазина
    shelf.run(con, mock_http(tmp_path / "c", routes), samara)
    assert crawl_rows(con)[("996307", "juice")] == (1, 0, 0, "shop_mismatch")


def test_card_recheck_writes_no_crawl_summary(con, settings, tmp_path):
    counts = {"products": 0, "skipped": 0, "brands_new": 0}
    shelf.read_product(con, mock_http(tmp_path, magnit_routes()), settings, "992301", "/product/1-moy", "juice",
                       counts, max_age_days=0, on_shelf=False)
    assert counts["products"] == 0 and con.execute("SELECT COUNT(*) FROM shelf_item").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM shelf_crawl").fetchone()[0] == 0


def test_shelf_matches_requested_product_and_scrubs_personal_requisites(con, settings, tmp_path):
    number = "770000000001"
    routes = magnit_routes({"/product/1-moy": dict(sku="1", name=f"Нектар Мой {number}", brand="Мой",
                                                    manufacturer=f"Изготовитель, ИНН {number}")})
    route = "https://magnit.ru/product/1-moy"
    status, item, kind = routes[route]
    other = magnit_product_html(path="/product/22-other", sku="22", name="Чужой нектар", brand="Чужая")
    routes[route] = (status, other.encode() + item, kind)
    assert shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))["products"] == 1
    assert tuple(con.execute("SELECT sku, manufacturer_norm FROM shelf_item").fetchone()) == ("1", None)
    assert find_leaks(db.dump_text(con)) == []
    assert all(number.encode() not in body for body in cache_bodies(tmp_path))


@pytest.mark.parametrize(("response", "reason"), [
    ((503, b"", _HTML), "first_page_error"),
    ((200, magnit_category_html([]).encode(), _HTML), "category_format"),
])
def test_catalog_failures_leave_an_incomplete_crawl(con, settings, tmp_path, response, reason):
    routes = magnit_routes()
    routes[MAGNIT_CAT] = response
    shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))
    assert crawl_rows(con)[("992301", "juice")] == (1, 0, 0, reason)


def test_missing_card_leaves_an_incomplete_crawl(con, settings, tmp_path):
    routes = magnit_routes()
    del routes["https://magnit.ru/product/1-moy"]
    assert shelf.run(con, mock_http(tmp_path, routes), magnit_catalog(settings))["card_errors"] == 1
    assert crawl_rows(con)[("992301", "juice")] == (2, 2, 0, "card_error")


FIXTURES = Path(__file__).parent / "fixtures" / "magnit"
# Карточки разделов этапа 2А с magnit.ru (2026-10-10), обрезанные magnit.product_only: категория → (карточка, файл)
NEW_SECTION_CARDS = {
    "63983-testmmmoloko_maslo_yaytsa": (
        "/product/1000246228-leto_yaytsa_kurinoe_kategoriya_pervaya_10_0_65_kg_kartonnaya_upakovka_ooo_belyanka_16",
        "leto-belyanka.html"),
    "64605-testmmstirka_i_uborka": ("/product/1000427316-sr_vo_sanitarno_gigienicheskoe_chistin_universal_750gr",
                                    "chistin-stupinskiy-khz.html"),
    "64897-testmmbumaga_i_salfetki": ("/product/8000000036-belle_papielle_bumazhnye_polotentsa_3_sloya_2_rulona",
                                      "belle-papielle.html"),
}


def test_new_sections_are_read_into_their_categories(con, settings, tmp_path):
    def category(path):
        return magnit.category_url(path, shop="992301", shop_type=settings.magnit_shop_type, page=1)

    routes = {}
    for cat, (card, name) in NEW_SECTION_CARDS.items():
        routes[category(cat)] = (200, magnit_category_html([card]).encode(), _HTML)
        routes["https://magnit.ru" + card] = (200, (FIXTURES / name).read_bytes(), _HTML)
    cream = "/product/9-krem"  # косметика от предпринимателя: ФИО в базу не попадает
    routes[category("64901-testmmukhod_dlya_litsa_i_tela")] = (200, magnit_category_html([cream]).encode(), _HTML)
    routes["https://magnit.ru" + cream] = (200, magnit_product_html(
        path=cream, sku="9", name="Крем", brand="Бархатные ручки", manufacturer="ИП Петров Пётр Петрович").encode(), _HTML)
    one = dataclasses.replace(settings, magnit_shops=("992301",))
    assert shelf.run(con, mock_http(tmp_path, routes), one)["products"] == 4
    rows = {tuple(r) for r in con.execute("SELECT brand_raw, manufacturer_raw, category_id FROM shelf_item")}
    assert rows == {("Лето", "Белянка", "milk-butter-eggs"), ("Чистин", "Ступинский ХЗ", "household"),
                    ("Belle Papielle", "Архбум Тиссью Групп", "paper-napkins"),
                    ("Бархатные ручки", INDIVIDUAL, "face-body-care")}
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []


def test_scrub_cache_removes_old_catalog_and_unsafe_card_paths(settings, tmp_path):
    url = magnit.BASE + "/catalog/old"
    client = mock_http(tmp_path, {url: (200, REVIEWER.encode(), _HTML)})
    client.get(url, max_age_days=1)
    assert cli.main(["scrub-cache"]) == 0 and not cache_bodies(tmp_path)
    assert magnit.unsafe_path("/product/1-770000000001-x")
    assert magnit.unsafe_path("/product/1-%D0%98%D0%9F_foods")


def test_complete_crawl_alerts_on_decline(con, settings, tmp_path):
    from brands import problems

    store.meta_set(con, "shelf:coverage", '{"products":2000,"maker_ratio":1}')
    settings = magnit_catalog(settings)
    shelf.run(con, mock_http(tmp_path, review_routes()), settings)
    assert "source:shelf:coverage" in problems.load(settings)
