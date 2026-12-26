"""Контексты страниц сайта на синтетической выгрузке (tests/sitedata.py)."""
import pytest

from brands.site import pages, text
from brands.site.data import Data
from sitedata import AG, HOLDINGS, LOOP_A, LOOP_B, MAGNIT, MULTON, NASTY, make_export, namesake_export

BASE = "https://ktovladeet.ru"


def test_data_load_needs_export(tmp_path):
    with pytest.raises(FileNotFoundError, match="export"):
        Data.load(tmp_path)


def test_urls_and_names(d):
    assert d.org_url(AG) == "/company/ch-che-000-000-001/" and d.group_url(AG) == "/group/ch-che-000-000-001/"
    assert d.group_url(MULTON) is None  # «Мултон» — не верхний владелец
    assert d.name("brand:dobryy") == "Добрый" and d.name("tm:999001") == "знак № 999001"
    assert d.name("retailer:magnit") == "Магнит" and d.name("org:ru:7000000000") == "ru:7000000000"
    assert d.category_ids("drinks") >= {"drinks", "juice", "water"}
    assert MULTON in d.strong and d.checked[MULTON] == "2026-10-08"  # производитель Rich — из второй сборки
    assert d.checked["org:xx:NL:58229906"] == "2026-10-01"


def test_brand_page_chain_from_trademark(d):
    page = pages.brand_page(d, d.brands["dobryy"], BASE)
    assert page["path"] == "/brand/dobryy/" and page["title"] == "Кому принадлежит «Добрый»"
    assert page["answer"]["owners"] == [{"name": "Coca-Cola HBC AG", "url": "/company/ch-che-000-000-001/",
                                         "country": "Швейцария"}]
    assert page["answer"]["as_of"] == "01.10.2026" and not page["answer"]["by_maker"]
    (chain,) = page["chains"]
    assert [s["kind"] for s in chain["steps"]] == ["trademark", "holder", "owner", "owner", "end"]
    tm, holder, nl, ag, end = chain["steps"]
    assert tm["name"] == "№ 999001" and tm["note"] == "действует" and tm["url"].startswith("https://www1.fips.ru/")
    assert holder["url"] == "/company/7701215046/" and holder["level_label"] == "реестр"
    assert nl["share"] == "100%" and nl["since"] == "01.06.2005" and nl["note"] == "Нидерланды"
    assert nl["sources"] == [{"publisher": "ЕГРЮЛ", "date": "01.10.2026", "url": "https://egrul/m", "archived": False,
                              "more": 0}]
    assert end["name"] == "Публичная компания, акции обращаются на бирже"
    assert page["same_owner"][0]["brands"] == [{"name": "Rich", "url": "/brand/rich/"}]
    assert page["jsonld"][0]["@type"] == "Brand" and page["jsonld"][1]["name"] == "Coca-Cola HBC AG"


def test_brand_page_by_manufacturer_private_label_and_end_share(d):
    moya = pages.brand_page(d, d.brands["moya-tsena"], BASE)
    assert moya["answer"]["by_maker"] and moya["private_label"] == ["Магнит"]
    assert moya["chains"][0]["steps"][-1]["name"] == "Учредитель — АО; акционеры АО в ЕГРЮЛ не раскрываются"
    loop = pages.brand_page(d, d.brands["petlya"], BASE)
    assert loop["chains"][0]["steps"][-1]["name"] == "Дальше — физические лица, 40% (не показываем)"


def test_unconfirmed_links_are_listed_and_chain_gets_not_researched(d):
    page = pages.brand_page(d, d.brands["temnyy"], BASE)
    assert page["chains"][0]["steps"][-1]["name"] == "Не исследовано"
    what = {(u["what"], u["relation"], u["who"]) for u in page["unconfirmed"]}
    assert ("Товарный знак № 999002", "правообладатель", "ООО «Петля-А»") in what
    assert (d.name(NASTY), "возможный владелец", "Coca-Cola HBC AG") in what


def test_joint_ownership_chain_ends_with_joint_not_not_researched(d):
    step = {"kind": "manufacturer", "ref": LOOP_A, "share": None, "level": "company_report", "sources": [],
            "since": None, "checked_at": "2026-10-01T12:00:00+00:00"}
    view = pages.chain_view(d, {"start": "manufacturer", "start_ref": LOOP_A, "top": LOOP_A, "joint": True,
                                "steps": [step]}, "brand:petlya")
    assert view["steps"][-1]["name"] == "Контролирующего участника нет — совместное владение"
    assert view["joint"] == [{"name": "ООО «Петля-Б»", "url": "/company/7800000004/", "share": "60%"}]


def test_brand_without_chain(d):
    page = pages.brand_page(d, d.brands["pustoy"], BASE)
    assert page["chains"] == [] and page["answer"]["owners"] == [] and page["indexable"] is False


@pytest.mark.parametrize("tops", [["org:missing"], [AG, "org:missing"]])
def test_brand_answer_uses_only_owners_present_in_export(d, tops):
    d.brands["rich"]["tops"] = tops
    page = pages.brand_page(d, d.brands["rich"], BASE)
    owners = page["answer"]["owners"]
    assert len(owners) == int(AG in tops)
    assert "missing" not in page["description"] and "missing" not in page["share"]["text"]
    if AG in tops:
        assert owners[0]["name"] == "Coca-Cola HBC AG" and page["owner"]
    else:
        assert "владелец не установлен" in page["description"] and page["owner"] is None


def test_history_and_competitors(d):
    rich = pages.brand_page(d, d.brands["rich"], BASE)
    assert rich["history"] == []  # владелец впервые появился в данных 08.10 — это не смена владельца
    moya = pages.brand_page(d, d.brands["moya-tsena"], BASE)
    assert moya["competitors"] == []  # в «Воде» у «Пустого» владельца нет — других групп нет


def test_history_shows_owner_changes_not_first_appearance(d):
    d.brands["dobryy"]["history"] = [{"date": "2026-10-01", "before": [], "after": [AG]},
                                     {"date": "2026-10-08", "before": [AG], "after": [MAGNIT]},
                                     {"date": "2026-10-09", "before": [MAGNIT], "after": []}]
    history = pages.brand_page(d, d.brands["dobryy"], BASE)["history"]
    assert [(h["date"], [o["name"] for o in h["before"]], [o["name"] for o in h["after"]]) for h in history] == [
        ("08.10.2026", ["Coca-Cola HBC AG"], ["ПАО «Магнит»"]), ("09.10.2026", ["ПАО «Магнит»"], [])]


def test_company_page(d):
    page = pages.company_page(d, d.orgs[MULTON], BASE)
    assert page["path"] == "/company/7701215046/" and ("ИНН", "7701215046") in page["details"]
    assert page["owners"][0]["name"] == "Coca-Cola HBC Holdings B.V." and page["owners"][0]["share"] == "100%"
    assert [t["status"] for t in page["trademarks"]] == ["действует"]
    assert page["brands"] == [{"name": "Rich", "url": "/brand/rich/"}, {"name": "Добрый", "url": "/brand/dobryy/"}]
    assert page["jsonld"][0]["taxID"] == "7701215046" and page["indexable"]
    nasty = pages.company_page(d, d.orgs[NASTY], BASE)
    assert nasty["owners"][0]["dashed"] and "parentOrganization" not in nasty["jsonld"][0]


def test_group_page_tree_lists_controlled_company(d):
    page = pages.group_page(d, LOOP_B, BASE)
    (a,) = page["tree"]
    assert a["name"] == "ООО «Петля-А»" and a["share"] == "60%" and a["children"] == []
    ag = pages.group_page(d, AG, BASE)
    assert ag["total"] == "2 бренда"
    # владелец «Тёмного» связан с AG только статьёй — в дерево группы не попадает
    assert [n["name"] for n in ag["tree"]] == ["Coca-Cola HBC Holdings B.V."]
    assert [n["name"] for n in ag["tree"][0]["children"]] == ["ООО «Мултон Партнерс»"]
    assert pages.company_page(d, d.orgs[AG], BASE)["children"] == [
        {"name": "Coca-Cola HBC Holdings B.V.", "url": "/company/nl-58229906/", "share": ""}]


def test_category_page_concentration(d):
    juice = pages.category_page(d, "juice", BASE)
    assert juice["concentration"] == "1 крупнейшая группа владеет 100% брендов категории"
    water = pages.category_page(d, "water", BASE)
    assert water["concentration"] == ("1 крупнейшая группа владеет 50% брендов категории; "
                                      "у 1 бренда владелец не установлен")
    assert water["groups"][0]["group"]["name"] == d.name(MAGNIT)
    drinks = pages.category_page(d, "drinks", BASE)
    assert {c["name"] for c in drinks["children"]} >= {"Вода", "Соки, нектары, морсы"}


def test_changes_are_described(d):
    page = pages.changes_page(d, BASE)
    (day,) = page["days"]
    assert day["date"] == "08.10.2026"
    texts = [i["text"] for i in day["items"]]
    assert texts[0] == "«Rich» · Группа изготовителя по этикетке — Coca-Cola HBC AG. Сведений о переходе прав нет."
    assert f"Добавлено: {d.name(NASTY)}: владелец — Coca-Cola HBC AG (не подтверждено)" in texts
    assert "Добавлено: «Rich»: производитель — ООО «Мултон Партнерс» (отчёт компании)" in texts


def test_trademark_change_links_to_holder_not_to_brand(d):
    d.brands["001"] = {**d.brands["rich"], "id": "001"}  # «tm:999001»[6:] == «001» — раньше ссылка шла сюда
    change = {"kind": "edge", "change": "added", "subject": "tm:999001", "relation": "holder", "object": MULTON,
              "before": None, "after": {"level": "registry", "share": None}, "date": "2026-10-08", "build": 2}
    assert pages.describe_change(d, change)["url"] == "/company/7701215046/"
    gone = {**change, "object": "org:ru:7000000000"}  # правообладателя уже нет в выгрузке — без ссылки
    assert pages.describe_change(d, gone)["url"] is None


def test_chain_end_change_uses_readable_label(d):
    change = {"kind": "edge", "change": "removed", "subject": AG, "relation": "chain_end", "object": "end:persons",
              "before": {"level": "registry", "share": 60}, "after": None, "date": "2026-10-08", "build": 2}
    item = pages.describe_change(d, change)
    assert text.END_LABELS["persons"] in item["text"] and "end:persons" not in item["text"]
    assert "60%" in item["text"] and item["url"] == d.org_url(AG)


def test_category_groups_computed_once_per_category(d, monkeypatch):
    calls = []
    original = d.category_ids
    monkeypatch.setattr(d, "category_ids", lambda c: calls.append(c) or original(c))
    for _ in range(2):
        for brand in d.brands.values():
            pages.brand_page(d, brand, BASE)
    assert sorted(calls) == sorted(set(calls))


def test_brand_in_category_missing_from_config(d):
    del d.categories["water"]  # категорию убрали из конфига, а бренд в базе остался к ней привязан
    page = pages.brand_page(d, d.brands["pustoy"], BASE)  # в «Воде» есть чужая группа — «Моя цена»
    assert page["categories"] == [] and page["competitors"] == []


def test_chain_org_missing_from_export(d):
    del d.orgs[HOLDINGS]
    (chain,) = pages.brand_page(d, d.brands["dobryy"], BASE)["chains"]
    holdings = chain["steps"][2]
    assert (holdings["name"], holdings["url"], holdings["note"]) == ("xx:NL:58229906", None, "")
    assert [n["name"] for n in pages.group_page(d, AG, BASE)["tree"]] == []


def test_home_examples_prefer_brands_with_more_items_on_shelf(d):
    page = pages.home_page(d, BASE)
    assert "Кто владеет" not in page["title"]  # название сайта добавляет base.html
    # «Тёмный» — цепочка из одного звена, «Пустой» — без цепочки: в примеры не идут
    assert [e["name"] for e in page["examples"]] == ["Добрый", "Моя цена", "Rich", "Петля"]
    assert page["categories"][0]["name"] == "Напитки" and page["categories"][0]["count"] == 6


def test_data_load_refuses_other_contract(con, settings):
    import json

    out = make_export(con, settings)
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    (out / "meta.json").write_text(json.dumps({**meta, "contract": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="контракту 1"):
        Data.load(out)


def test_names_come_from_display(d):
    d.orgs[MULTON]["display"] = "Мултон"
    assert d.name(MULTON) == "Мултон"
    page = pages.company_page(d, d.orgs[MULTON], BASE)
    assert page["title"] == "Мултон" and ("В реестре", "ООО «Мултон Партнерс»") in page["details"]
    assert ("В реестре", "Coca-Cola HBC AG") not in pages.company_page(d, d.orgs[AG], BASE)["details"]


def test_owner_card(d):
    card = pages.owner_card(d, AG)
    assert (card["name"], card["url"], card["rank"]) == ("Coca-Cola HBC AG", "/group/ch-che-000-000-001/", 1)
    assert (card["sub"], card["foreign"], card["private"]) == ("Швейцария · публичная компания", True, False)
    assert (card["share"], card["bar"], card["brands_label"], card["niches_label"]) == ("40%", 100.0, "2 бренда",
                                                                                         "1 ниша")
    assert card["brands"] == [{"name": "Добрый", "url": "/brand/dobryy/"}, {"name": "Rich", "url": "/brand/rich/"}]
    magnit = pages.owner_card(d, MAGNIT)
    assert (magnit["rank"], magnit["bar"], magnit["private"], magnit["foreign"]) == (2, 50.0, True, False)


def test_home_market_blocks(d):
    page = pages.home_page(d, BASE)
    assert page["market"] and [s["value"] for s in page["stats"]] == ["6", "4", "8", "10"]
    (drinks,) = page["sections"]
    mx = drinks["matrix"]
    assert [n["name"] for n in mx["niches"]] == ["Вода", "Газированные напитки", "Соки, нектары, морсы",
                                                 "Холодный чай и квас"]
    assert mx["rows"][0]["name"] == "Coca-Cola HBC AG" and mx["rows"][0]["share"] == "40%"
    assert mx["rows"][0]["cells"][2] == {"text": "100%", "heat": "h5"} and mx["rows"][0]["cells"][0]["text"] == ""
    assert mx["unknown"]["share"] == "20%" and mx["unknown"]["cells"][0]["text"] == "50%"
    assert [c["id"] for c in page["collections"]] == ["top", "foreign", "ru", "private"]
    assert [c["name"] for c in page["collections"][1]["cards"]] == ["Coca-Cola HBC AG"]
    (group,) = page["niche_groups"]
    water = group["niches"][0]
    assert (water["name"], water["meta"]) == ("Вода", "2 бренда · 4 товара")
    assert water["split"] == [50.0, 0.0] and water["unknown"] == 50.0
    assert water["leaders"] == [{"name": "ПАО «Магнит»", "share": "50%"}]


def test_companies_page(d):
    page = pages.companies_page(d, BASE)
    assert page["path"] == "/companies/" and page["indexable"]
    assert [r["name"] for r in page["rows"]][:2] == ["Coca-Cola HBC AG", "ПАО «Магнит»"]


def test_group_page_market(d):
    page = pages.group_page(d, AG, BASE)
    assert page["card"]["rank"] == 1 and page["registry"] == ""
    (juice,) = page["niches"]
    assert (juice["niche"]["name"], juice["share"], juice["bar"], juice["pos"]) == ("Соки, нектары, морсы", "100%",
                                                                                   100.0, "№ 1 из 1")
    assert juice["brands"] == [{"name": "Добрый", "url": "/brand/dobryy/", "items": "3", "allocated": ""},
                               {"name": "Rich", "url": "/brand/rich/", "items": "1", "allocated": ""}]
    assert str(page["scheme"]).startswith("<svg") and page["scheme_tree"]["kind"] == "top"
    assert [r["name"] for r in page["rivals"]] == []  # в «Соках» других владельцев нет


def test_category_page_market(d):
    water = pages.category_page(d, "water", BASE)
    assert [s["value"] for s in water["market"]["stats"]] == ["50%", "50%", "1", "50%"]
    assert water["market"]["rows"][0]["name"] == "ПАО «Магнит»" and water["market"]["rows"][0]["items"] == "2 товара"
    assert water["market"]["unknown"]["share"] == "50%" and water["matrix"] is None and water["niches"] == []
    drinks = pages.category_page(d, "drinks", BASE)
    assert drinks["matrix"]["rows"][0]["name"] == "Coca-Cola HBC AG" and len(drinks["niches"]) == 4
    assert pages.category_page(d, "energy-beer", BASE)["market"] is None


def test_category_sample_without_crawl_summaries(d):
    """Выгрузка с базы до итогов обхода: блок «Выборка» собирается, про обход — «итогов ещё нет»."""
    sample = pages.category_page(d, "water", BASE)["market"]["sample"]
    assert sample == {"has_crawl": False, "attempt": "", "shops": [], "observed": "01.10.2026", "full": "", "items": "4 товара",
                      "owned": "50%", "partial": False, "shift": "", "chains": "01.10.2026"}


def test_category_sample_from_crawl_summaries(d):
    d.categories["juice"]["coverage"].update(
        crawled_at="2026-10-05", full_at="2026-09-01", partial=True, listed=12, listed_prev_full=18,
        shops=[{"code": "992301", "name": "Краснодар, Юг", "complete": True},
               {"code": "111111", "name": None, "complete": False}])
    sample = pages.category_page(d, "juice", BASE)["market"]["sample"]
    assert sample["shops"] == [{"name": "Краснодар, Юг", "incomplete": False},
                               {"name": "магазин 111111", "incomplete": True}]  # без подписи — кодом
    assert (sample["has_crawl"], sample["observed"], sample["full"], sample["partial"]) == (
        True, "01.10.2026", "01.09.2026", True)
    assert sample["attempt"] == "05.10.2026"
    assert "Обход 05.10.2026 неполный" in pages.category_page(d, "juice", BASE)["share"]["text"]
    assert sample["shift"] == ("В последнем обходе в списках магазинов 12 товаров против 18 в прошлом полном обходе "
                               "(−33%): состав выборки изменился, и доли могут сдвинуться не из-за ассортимента.")
    d.memo.clear()
    d.categories["juice"]["coverage"].update(listed=21)  # +17% — в пределах порога market.SAMPLE_SHIFT
    assert pages.category_page(d, "juice", BASE)["market"]["sample"]["shift"] == ""


def test_home_names_the_shops_and_the_shelf_date(d):
    # строка под поиском: сколько магазинов в выборке и на какую дату полка; итогов обхода нет — без числа
    assert pages.home_page(d, BASE)["shelf"] == {"shops": "", "date": text.ru_date(d.meta["shelf_date"])}
    d.categories["juice"]["coverage"]["shops"] = [{"code": "992301", "name": "Краснодар, Юг", "complete": True},
                                                  {"code": "996307", "name": None, "complete": True}]
    d.categories["water"]["coverage"]["shops"] = [{"code": "992301", "name": "Краснодар, Юг", "complete": False}]
    assert pages.home_page(d, BASE)["shelf"]["shops"] == "2 магазинах"


def test_brand_page_market(d):
    page = pages.brand_page(d, d.brands["dobryy"], BASE)
    assert page["owner"]["name"] == "Coca-Cola HBC AG"
    assert page["shelf"] == [{"niche": {"name": "Соки, нектары, морсы", "url": "/category/juice/"},
                              "items": "3 товара из 4", "share": "75%"}]
    assert page["rivals"]["niche"] == "Соки, нектары, морсы" and [r["name"] for r in page["rivals"]["rows"]] == [
        "Coca-Cola HBC AG"]
    assert 'class="n-hl"' in str(page["scheme"])
    empty = pages.brand_page(d, d.brands["pustoy"], BASE)
    assert empty["owner"] is None and empty["scheme"] == "" and empty["rivals"]["rows"] == [
        {"name": "ПАО «Магнит»", "url": "/group/2309085638/", "brands": "Моя цена", "share": "50%"}]


def test_same_day_sources_of_one_publisher_show_once(d):
    """Двенадцать карточек «Магнита» одного дня под звеном — одна ссылка, а не двенадцать одинаковых подписей."""
    first, second = sorted(d.sources)[:2]
    d.sources[second] = {**d.sources[first], "id": second, "url": "https://magnit.ru/product/other"}
    (view,) = pages._sources(d, [first, second])
    assert view["url"] == d.sources[first]["url"] and view["more"] == 1  # «и ещё 1» — сколько ссылок склеено
    d.sources[second] = {**d.sources[second], "published_at": "2026-09-01"}
    assert [v["date"] for v in pages._sources(d, [first, second])] == [view["date"], "01.09.2026"]


def test_items_of_brand_split_between_owners_are_not_rounded_to_zero(d):
    d.brands["rich"]["tops"] = [AG, MAGNIT]  # единственный товар Rich делится между двумя владельцами
    juice = pages.category_page(d, "juice", BASE)
    assert [(r["name"], r["items"], r["share"]) for r in juice["market"]["rows"]] == [
        ("Coca-Cola HBC AG", "3,5 товара", "88%"), ("ПАО «Магнит»", "0,5 товара", "13%")]
    magnit = pages.group_page(d, MAGNIT, BASE)
    assert magnit["stats"][-1] == {"value": "2,5", "label": "товара в каталоге"}
    assert {"name": "Rich", "url": "/brand/rich/", "items": "1", "allocated": "0,5"} in [
        b for n in magnit["niches"] for b in n["brands"]]


def test_niche_row_lists_first_brands_and_points_to_the_rest(d):
    """Марок у владельца в нише больше шести — показываются шесть и ссылка на остальные (решение владельца
    2026-10-12); у «Владелец не установлен» — так же, фильтром «без цепочки»."""
    for i in range(8):
        d.brands[f"x{i}"] = {**d.brands["rich"], "id": f"x{i}", "name": f"Марка {i}", "shelf": {"juice": 1}}
        d.brands[f"u{i}"] = {**d.brands["pustoy"], "id": f"u{i}", "name": f"Ничья {i}", "shelf": {"juice": 1}}
    juice = pages.category_page(d, "juice", BASE)["market"]
    row = juice["rows"][0]
    assert [b["name"] for b in row["brands"]] == ["Добрый", "Rich", "Марка 0", "Марка 1", "Марка 2", "Марка 3"]
    assert row["more"] == {"count": 4, "url": "/explore/#cat=juice&owner=ch-che-000-000-001&shelf=fresh"}
    lost = juice["unknown"]
    assert len(lost["brands"]) == 6 and lost["more"] == {"count": 2, "url": "/explore/#cat=juice&shelf=unknown"}
    assert pages.category_page(d, "water", BASE)["market"]["rows"][0]["more"] is None


def test_top_owners_label_follows_their_number(d):
    assert pages.category_page(d, "drinks", BASE)["market"]["stats"][1]["label"] == "у трёх крупнейших владельцев"
    assert pages.category_page(d, "water", BASE)["market"]["stats"][1]["label"] == "у единственного владельца"
    d.memo.clear()
    d.brands["rich"]["tops"] = [MAGNIT]
    assert pages.category_page(d, "juice", BASE)["market"]["stats"][1]["label"] == "у двух владельцев"


def test_companies_title_without_shelf_items_does_not_promise_shelf(d):
    assert pages.companies_page(d, BASE)["title"] == "Компании: у кого сколько полки"
    d.memo.clear()
    for brand in d.brands.values():
        brand["shelf"] = {}
    assert pages.companies_page(d, BASE)["title"] == "Компании"


def test_retailer_collection_lists_retailers_not_their_suppliers(d):
    """Собственную марку сети делает и сторонний завод: его группа в «Марки сетей» не идёт."""
    d.brands["dobryy"]["kind"] = "private_label"
    assert pages.owner_card(d, MAGNIT)["private"] and not pages.owner_card(d, AG)["private"]


def test_ranking_is_computed_once(d, monkeypatch):
    from brands.site import market

    calls = []
    original = market.owner_items
    monkeypatch.setattr(market, "owner_items", lambda d_, ref: calls.append(ref) or original(d_, ref))
    first = market.ranking(d)
    seen = len(calls)
    assert market.ranking(d) == first and len(calls) == seen


def test_map_page_counts_owners_and_brands(d):
    page = pages.map_page(d, BASE)
    assert (page["path"], page["title"], page["indexable"]) == ("/map/", "Карта владельцев", True)
    assert page["counts"] == "4 владельца и 6 брендов в справочнике, на полке — 6 брендов; у 1 бренда владелец не установлен"
    assert page["shares"] and str(page["map"]).startswith('<svg class="tree map"')


def test_brand_answer_states_basis_date_and_bound_of_knowledge(d):
    """Ответ карточки: результат → основание → дата → граница знания; основание у цепочки от этикетки — с оговоркой."""
    dobryy = pages.brand_page(d, d.brands["dobryy"], BASE)
    assert dobryy["basis"] == {"start": ["по товарному знаку"], "levels": ["реестр", "пресса, 2+ источника"],
                               "by_maker": False, "bound": ["Публичная компания, акции обращаются на бирже"]}
    rich = pages.brand_page(d, d.brands["rich"], BASE)["basis"]
    assert rich["start"] == ["по производителю с этикетки"] and rich["by_maker"]
    assert pages.brand_page(d, d.brands["temnyy"], BASE)["basis"]["bound"] == ["Не исследовано"]
    assert pages.brand_page(d, d.brands["pustoy"], BASE)["basis"] is None  # цепочки нет — нечего обосновывать


def test_brand_actions_compare_group_and_sources(d):
    page = pages.brand_page(d, d.brands["dobryy"], BASE)
    assert page["actions"] == {"compare": "/compare/#a=dobryy", "group": "/group/ch-che-000-000-001/",
                               "group_label": "Все марки группы — 2", "sources": "#evidence"}
    empty = pages.brand_page(d, d.brands["pustoy"], BASE)["actions"]
    assert empty["group"] is None and empty["sources"] is None  # группы и цепочки нет — нет и ссылок на них


def test_brand_share_text_carries_date_basis_and_shelf_caveat(d):
    share = pages.brand_page(d, d.brands["dobryy"], BASE)["share"]
    assert share["url"] == "https://ktovladeet.ru/brand/dobryy/"
    assert share["text"] == (
        "«Добрый»: группа правообладателя знака — Coca-Cola HBC AG (Швейцария).\n"
        "Основание: по товарному знаку; звенья — реестр, пресса, 2+ источника.\n"
        "По данным на 01.10.2026.\n"
        "Доля полки: 75% ниши «Соки, нектары, морсы» (3 товара из 4) — по каталогу «Магнита», не продажи.\n"
        "Цепочка и источники (страница обновляется): https://ktovladeet.ru/brand/dobryy/#evidence")
    d.brands["rich"]["stale"] = True
    rich = pages.brand_page(d, d.brands["rich"], BASE)["share"]["text"]
    assert "Основание: по производителю с этикетки — общий производитель не доказывает прав на марку" in rich
    assert "(устарело)" in rich
    pustoy = pages.brand_page(d, d.brands["pustoy"], BASE)["share"]["text"]
    assert pustoy.startswith("«Пустой»: владелец не установлен.\n") and "#evidence" not in pustoy
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    d.memo.clear()
    two = pages.brand_page(d, d.brands["rich"], BASE)["share"]["text"]
    assert two.startswith("«Rich»: группы производителей по этикетке — Coca-Cola HBC AG (Швейцария); ПАО «Магнит» (Россия).\n")
    assert "товары марки поделены между 2 группами поровну, условно" in two


def test_brand_with_several_groups_marks_conditional_split(d):
    """Товары марки с двумя группами делятся поровну — карточка говорит, что это условность расчёта, и откуда группы."""
    assert pages.brand_page(d, d.brands["rich"], BASE)["split"] is None
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    d.brands["rich"]["chains"].append({**d.brands["moya-tsena"]["chains"][0]})
    split = pages.brand_page(d, d.brands["rich"], BASE)["split"]
    assert split["groups"] == "2 группами" and split["each"] == "0,5 товара"
    assert [(c["start"], c["top"]["name"]) for c in split["chains"]] == [
        ("по производителю с этикетки", "Coca-Cola HBC AG"), ("по производителю с этикетки", "ПАО «Магнит»")]


def _brand_like(d, source: str, brand_id: str, **fields) -> None:
    d.brands[brand_id] = {**d.brands[source], "id": brand_id, **fields}


def test_other_groups_in_niche_exclude_same_group_and_count_unknown(d):
    """«Другие группы в нише»: марки с другой верхней группой; марки той же группы (и с общей) — нет; без группы —
    отдельной строкой «недостаточно данных», а не «независимые»."""
    _brand_like(d, "moya-tsena", "x", name="Икс", shelf={"juice": 2}, categories=["juice"])          # Магнит
    _brand_like(d, "rich", "y", name="Игрек", tops=[AG, MAGNIT], shelf={"juice": 1}, categories=["juice"])  # общая
    _brand_like(d, "pustoy", "u", name="Ничья", shelf={"juice": 5}, categories=["juice"])           # без группы
    other = pages.brand_page(d, d.brands["dobryy"], BASE)["other_groups"]
    assert other["niche"] == {"name": "Соки, нектары, морсы", "url": "/category/juice/"}
    assert other["rows"] == [{"brand": {"name": "Икс", "url": "/brand/x/"},
                              "groups": [{"name": "ПАО «Магнит»", "url": "/group/2309085638/"}],
                              "basis": "по производителю", "as_of": pages.text.ru_date(d.brands["x"]["as_of"]),
                              "stale": False, "compare": "/compare/#a=dobryy&b=x"}]
    assert other["unknown"] == {"count": "1 марки", "url": "/explore/#cat=juice&shelf=unknown"}  # «у 1 марки»
    # у марки без своей группы «другую группу» установить нельзя — блока нет
    assert pages.brand_page(d, d.brands["u"], BASE)["other_groups"] is None


def test_section_short_ranking_with_rest_unknown_and_denominator(d, monkeypatch):
    monkeypatch.setattr(pages, "SHORT_ROWS", 2)
    m = pages.category_page(d, "drinks", BASE)["market"]
    assert m["total"] == "10 товаров"
    short = m["short"]
    assert [(r["name"], r["items"], r["share"]) for r in short["rows"]] == [
        ("Coca-Cola HBC AG", "4 товара", "40%"), ("ПАО «Магнит»", "2 товара", "20%")]
    assert short["rest"] == {"label": "Остальные 2 владельца", "items": "2 товара", "share": "20%"}
    assert short["unknown"] == {"items": "2 товара", "share": "20%"}
    juice = pages.category_page(d, "juice", BASE)["market"]
    assert juice["short"] is None  # у ниши короткий рейтинг — сам список «Доли полки»
    assert juice["total"] == "4 товара"


def test_category_shows_conditional_split_and_single_group_view(d):
    juice = pages.category_page(d, "juice", BASE)["market"]
    assert juice["split"] is None and juice["single"] is None  # у всех марок одна группа — нечего объяснять
    d.memo.clear()
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    juice = pages.category_page(d, "juice", BASE)["market"]
    assert juice["split"] == ("Из 4 товаров 1 товар — у 1 марки с несколькими верхними группами: такие товары поделены "
                              "между группами поровну. Это условность расчёта, а не доля прав, поставок или продаж.")
    assert [r["split"] for r in juice["rows"]] == ["из них 0,5 — условно", "из них 0,5 — условно"]
    single = juice["single"]
    assert single["total"] == "3 товара" and single["left_out"] == "1 товар марок с несколькими группами"
    assert [(r["name"], r["items"], r["share"]) for r in single["rows"]] == [("Coca-Cola HBC AG", "3 товара", "100%")]


def test_group_and_category_share_texts(d):
    group = pages.group_page(d, AG, BASE)["share"]
    assert group == {"url": "https://ktovladeet.ru/group/ch-che-000-000-001/", "text": (
        "Coca-Cola HBC AG: 2 бренда, 40% всей полки (4 товара из 10) — по каталогу «Магнита», не продажи.\n"
        "Сильнее всего: «Соки, нектары, морсы» — 100%, № 1 из 1.\n"
        "Данные на 08.10.2026; цепочки и источники — на страницах брендов (страница обновляется): "
        "https://ktovladeet.ru/group/ch-che-000-000-001/")}
    water = pages.category_page(d, "water", BASE)["share"]
    assert water["text"] == (
        "Вода: ПАО «Магнит» — 50%; владелец не установлен — 50%.\n"
        "Доля полки — от 4 товаров в каталоге «Магнита», не продажи; наблюдение полки 01.10.2026.\n"
        "Подробнее (страница обновляется): https://ktovladeet.ru/category/water/")
    assert pages.category_page(d, "energy-beer", BASE)["share"] is None  # долей нет — справки о долях нет


def test_namesakes_get_their_section_and_link_each_other(con, settings):
    d = Data.load(namesake_export(con, settings))
    assert d.brands["dobryy"]["name"] == "Добрый (напитки)"
    assert d.brands["pustoy"]["name"] == "Добрый (молочные продукты)"
    assert d.brands["rich"]["name"] == "Rich"  # не тёзка — без раздела
    assert d.namesakes == {"dobryy": ["pustoy"], "pustoy": ["dobryy"]}
    page = pages.brand_page(d, d.brands["dobryy"], BASE)
    assert page["title"] == "Кому принадлежит «Добрый (напитки)»"
    assert page["namesakes"] == [{"name": "Добрый (молочные продукты)", "url": "/brand/pustoy/"}]
    assert pages.brand_page(d, d.brands["rich"], BASE)["namesakes"] == []


def test_fresh_scope_and_ties_use_counts_not_rounded_shares(d):
    d.brands["rich"]["tops"] = [MAGNIT]
    d.brands["rich"]["shelf"] = {"juice": 3}
    d.brands["old"] = dict(d.brands["rich"], id="old", shelf={})
    home = pages.home_page(d, BASE)
    assert sum(c["count"] for c in home["coverage"]) == 6
    assert "ещё 1 в справочнике" in str(pages.shelf_page(d, BASE)["catalog"])
    assert "7 брендов в справочнике, на полке — 6 брендов" in pages.map_page(d, BASE)["counts"]
    first, second = pages.category_page(d, "juice", BASE)["market"]["rows"]
    assert first["ties"][0]["url"] == second["url"] and first["ties"][0]["count"] == "3 товара"
    d.brands["rich"]["shelf"] = {"juice": 1001}
    d.brands["dobryy"]["shelf"] = {"juice": 1000}
    d.memo.clear()
    rows = pages.category_page(d, "juice", BASE)["market"]["rows"]
    assert rows[0]["share"] == rows[1]["share"] and not rows[0]["ties"]


def test_failed_crawl_does_not_change_the_observation_in_the_note(d):
    coverage = d.categories["juice"]["coverage"]
    coverage.update(crawled_at="2026-12-16", partial=True, listed=0)
    note = pages.category_page(d, "juice", BASE)["share"]["text"]
    assert "наблюдение полки 01.10.2026" in note and "Обход 16.12.2026 неполный" in note
    coverage.update(crawled_at="2026-10-01", partial=False)
    assert "неполный" not in pages.category_page(d, "juice", BASE)["share"]["text"]
