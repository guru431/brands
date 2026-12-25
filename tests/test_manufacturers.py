import datetime as dt

import pytest

from brands import clock
from brands.norm import searchable_name
from brands.steps import manufacturers, shelf
from fakes import FakeEgrul, FakeGleif, mock_http
from samples import (EGRUL_SEARCH_MULTON, OOO_SISTEMA, PAO_SISTEMA, declare_pair, egrul_text, legacy, magnit_routes,
                     magnit_catalog, record, shelf_pair, upsert_ru_org)


def test_new_pair_gets_card_org_and_two_claims(con, settings):
    declare_pair(con, shelf_pair(con, "Snickers", "Марс", "candy-chocolate"), "Марс", "5045016560")
    egrul = FakeEgrul(companies={"5045016560": egrul_text("5045016560", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "МАРС"',
                                                          'ООО "МАРС"', okved="10.82 Производство какао")})
    counts = manufacturers.run(con, egrul, settings)
    assert (counts["cards"], counts["claims"], counts["registry_claims"]) == (1, 1, 1)
    kinds = {r[0] for r in con.execute("SELECT s.kind FROM claim c JOIN source s ON s.id = c.source_id "
                                       "WHERE c.subject = 'brand:snickers' AND c.object = 'org:ru:5045016560'")}
    assert kinds == {"retailer", "registry"}
    assert con.execute("SELECT name FROM org WHERE id = 'ru:5045016560'").fetchone()[0]


def test_liquidated_registry_inn_is_rejected_for_good(con, settings):
    # Review Focus 5
    declare_pair(con, shelf_pair(con, "Старая", "Старая"), "Старая", "7700000009")
    egrul = FakeEgrul(companies={"7700000009": egrul_text("7700000009", 'ООО "СТАРАЯ"', 'ООО "СТАРАЯ"', liquidated=True)})
    assert manufacturers.run(con, egrul, settings)["rejected"] == 1
    assert manufacturers.run(con, egrul, settings)["cards"] == 0 and len(egrul.calls) == 1
    assert con.execute("SELECT COUNT(*) FROM claim WHERE relation = 'manufacturer'").fetchone()[0] == 0


def test_failed_card_is_retried_after_30_days(con, settings):
    declare_pair(con, shelf_pair(con, "Новая", "Новая"), "Новая", "7700000008")
    egrul = FakeEgrul()                                   # выписки нет — EgrulError
    manufacturers.run(con, egrul, settings)
    manufacturers.run(con, egrul, settings)
    assert len(egrul.calls) == 1
    clock.set_now(clock.now() + dt.timedelta(days=31))
    manufacturers.run(con, egrul, settings)
    assert len(egrul.calls) == 2


def test_new_brand_under_old_name_without_registry_gets_no_claim(con, settings):
    # Review Focus 4
    legacy(con, "Добрый", "Мултон Партнерс", "ru:7701215046")
    shelf_pair(con, "Новинка", "Мултон Партнерс")
    manufacturers.run(con, FakeEgrul(), settings)
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'brand:novinka'").fetchone()[0] == 0


def test_private_label_of_the_retailer_is_linked_without_registry(con, settings):
    # Review Focus 4: собственная марка сети — юрлицо из [retailers], сверка с реестром не нужна
    legacy(con, "Магнит", "Тандер", "ru:2310031475", claim=False)
    manufacturers.run(con, FakeEgrul(), settings)
    assert [r[0] for r in con.execute("SELECT object FROM claim WHERE subject = 'brand:magnit'")] == ["org:ru:2310031475"]


@pytest.mark.parametrize("records, linked", [(1, True), (2, False)])
def test_foreign_pair_needs_a_single_gleif_record(con, settings, records, linked):
    brand = shelf_pair(con, "Zuegg", "Zuegg", "jam-honey")
    declare_pair(con, brand, "Zuegg", outcome="foreign", foreign_name="ZUEGG S.P.A.")
    found = [record(f"LEI{i:017d}", "ZUEGG S.P.A.", "IT", f"0138786021{i}") for i in range(records)]  # действующие
    counts = manufacturers.run(con, FakeEgrul(), settings, gleif=FakeGleif(searches={"ZUEGG S.P.A.": found}))
    assert (counts["foreign"], counts["rejected"]) == ((1, 0) if linked else (0, 1))


def test_card_fetching_leaves_a_third_of_the_limit(con, settings):
    for i in range(6):
        declare_pair(con, shelf_pair(con, f"Марка {i}", f"Завод {i}"), f"Завод {i}", f"770000001{i}")
    egrul = FakeEgrul(companies={f"770000001{i}": egrul_text(f"770000001{i}", f'ООО "ЗАВОД {i}"', f'ООО "ЗАВОД {i}"')
                                 for i in range(6)}, limit=6)
    counts = manufacturers.run(con, egrul, settings)
    assert counts["stopped"] == 1 and len(egrul.calls) == 4      # 2/3 лимита — шагу owners остаётся треть


def test_known_active_org_needs_no_card(con, settings):
    # юрлицо уже заведено по выписке (owners, другая пара): выписка не запрашивается; ликвидированное — запрашивается
    snickers, old = shelf_pair(con, "Snickers", "Марс", "candy-chocolate"), shelf_pair(con, "Старая", "Старая")
    declare_pair(con, snickers, "Марс", "5045016560")
    declare_pair(con, old, "Старая", "7700000009")
    upsert_ru_org(con, "5045016560")
    upsert_ru_org(con, "7700000009")
    con.execute("INSERT INTO org_card(org_id) VALUES ('ru:5045016560')")
    con.execute("UPDATE org SET status = 'liquidated' WHERE id = 'ru:7700000009'")
    egrul = FakeEgrul()
    counts = manufacturers.run(con, egrul, settings)
    assert (counts["known"], egrul.calls) == (1, [("company", "7700000009")])
    assert dict(con.execute("SELECT brand_id, org_id FROM maker_check").fetchall()) == {snickers: "ru:5045016560",
                                                                                        old: None}


def test_replacement_is_fetched_first(con, settings):
    # у replaced прежнее звено уже снято: при остановке по лимиту ЕГРЮЛ его замена не должна ждать новых пар
    declare_pair(con, shelf_pair(con, "Марка А", "Завод А"), "Завод А", "7700000016")
    declare_pair(con, shelf_pair(con, "Марка Б", "Завод Б"), "Завод Б", "7700000094", outcome="replaced")
    egrul = FakeEgrul(limit_after=1)
    manufacturers.run(con, egrul, settings)
    assert egrul.calls[0] == ("company", "7700000094")


def test_captcha_stops_and_keeps_the_pair_waiting(con, settings):
    declare_pair(con, shelf_pair(con, "Марка", "Завод"), "Завод", "7700000010")
    assert manufacturers.run(con, FakeEgrul(limit_after=0), settings)["stopped"] == 1
    assert tuple(con.execute("SELECT org_id, rejected FROM maker_check").fetchone()) == (None, None)


def test_service_failure_keeps_manufacturer_pair_due(con, settings, tmp_path):
    import httpx

    from brands.http import Http
    from brands.sources.egrul import Egrul

    declare_pair(con, shelf_pair(con, "Марка", "Завод"), "Завод", "7700000010")
    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(
        lambda request: httpx.Response(500 if request.method == "POST" else 404)), sleep=lambda s: None)
    assert manufacturers.run(con, Egrul(http), settings)["errors"] == 1
    assert tuple(con.execute("SELECT org_id, rejected, rejected_at FROM maker_check").fetchone()) == (None, None, None)


def test_brands_get_manufacturer_claims(con, settings, tmp_path):
    shelf.run(con, mock_http(tmp_path, magnit_routes()), magnit_catalog(settings))
    declare_pair(con, "moy", "ООО «Сады Придонья»", "3400000011")
    manufacturers.run(con, FakeEgrul(companies={"3400000011": egrul_text(
        "3400000011", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "САДЫ ПРИДОНЬЯ"', 'АО "САДЫ ПРИДОНЬЯ"')}), settings)
    claims = {tuple(r) for r in con.execute("SELECT subject, object, method FROM claim WHERE relation = 'manufacturer'")}
    assert claims == {("brand:moy", "org:ru:3400000011", "parser")}


def test_exact_org(con):
    fake = FakeEgrul(searches={"мултон партнерс": EGRUL_SEARCH_MULTON})
    assert manufacturers.exact_org(con, fake, "ООО «Мултон Партнерс»") == "ru:7701215046"
    assert manufacturers.exact_org(con, FakeEgrul(), "Неизвестная") is None


AO_RCOM = {"c": 'АО "Р-КОМ"', "n": 'АКЦИОНЕРНОЕ ОБЩЕСТВО "Р-КОМ"', "i": "9704154532", "k": "ul", "rn": "Г.Москва"}


def test_exact_org_narrows_an_ambiguous_match_by_the_legal_form(con):
    # пояснения АО «Система Финанс» (2025): «ПАО АФК «Система»» без ОПФ — «афк система», а это и ПАО, и действующее ООО
    # (выдача ЕГРЮЛ 2026-10-15); с формой из названия совпадение одно (решение владельца 2026-10-15)
    fake = FakeEgrul(searches={"афк система": [{**PAO_SISTEMA, "tot": "2"}, OOO_SISTEMA],
                               "ПАО АФК «Система»": [{**PAO_SISTEMA, "tot": "1"}]})
    assert manufacturers.exact_org(con, fake, "ПАО АФК «Система»") == "ru:7703104630"
    assert manufacturers.exact_org(con, fake, "АФК «Система»") is None  # формы нет — уточнять нечем
    ooo_only = FakeEgrul(searches={"афк система": [{**PAO_SISTEMA, "tot": "2"}, OOO_SISTEMA],
                                   "ЗАО АФК «Система»": [{**PAO_SISTEMA, "tot": "2"}, OOO_SISTEMA]})
    assert manufacturers.exact_org(con, ooo_only, "ЗАО АФК «Система»") is None  # той же формы нет ни одного


def test_exact_org_searches_with_the_form_when_the_listing_does_not_fit(con):
    # «р-ком» без ОПФ — выдача не умещается на странице; с формой — единственное АО (пояснения АО «Гранд-Трейд», 2025)
    fake = FakeEgrul(searches={"р-ком": [{**AO_RCOM, "tot": "57"}], "АО «Р-Ком»": [{**AO_RCOM, "tot": "1"}]})
    assert manufacturers.exact_org(con, fake, "АО «Р-Ком»") == "ru:9704154532"


def test_searchable_name_keeps_the_form_only_if_it_is_quoted():
    # LLM могла переписать форму неверно: уточнять поиск можно только формой, которая стоит в цитате
    quote = "Единственным акционером Общества является ПАО АФК «Система», которому принадлежит 100% акций"
    assert searchable_name("ПАО АФК «Система»", quote) == "ПАО АФК «Система»"
    assert searchable_name("ООО АФК «Система»", quote) == "афк система"
    assert searchable_name("АФК «Система»", quote) == "АФК «Система»"


def test_exact_org_refuses_a_listing_that_does_not_fit_the_page(con):
    # tot в первой строке — сколько юрлиц найдено всего: за первой страницей может быть второе одноимённое
    rows = [{**EGRUL_SEARCH_MULTON[0], "tot": "57"}, EGRUL_SEARCH_MULTON[1]]
    fake = FakeEgrul(searches={"мултон партнерс": rows, "ООО «Мултон Партнерс»": rows})
    assert manufacturers.exact_org(con, fake, "ООО «Мултон Партнерс»") is None  # и с формой не уместилась
    assert fake.calls == [("exact", "мултон партнерс"), ("exact", "ООО «Мултон Партнерс»")]
    assert manufacturers.exact_org(con, FakeEgrul(searches={"мултон партнерс": rows}), "Мултон Партнерс") is None


def test_complete_search_is_filtered_without_asking_again(con):
    fake = FakeEgrul(searches={"афк система": [{**PAO_SISTEMA, "tot": "2"}, OOO_SISTEMA]})
    assert manufacturers.exact_org(con, fake, "Публичное акционерное общество АФК «Система»") == "ru:7703104630"
    assert fake.calls == [("exact", "афк система")]
