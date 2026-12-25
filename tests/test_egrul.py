"""ЕГРЮЛ ФНС: разбор выписок (настоящие тексты из tests/fixtures/egrul и синтетика), поиск, клиент без кеша."""
import json

import httpx
import pytest

from brands import countries
from brands.http import Http
from brands.persons import find_leaks
from brands.sources import egrul
from brands.sources.egrul import FounderForeign, FounderRu
from fakes import mock_http
from samples import (EGRUL_SEARCH_MULTON, EGRUL_SEARCH_SADY, PERSON_STRINGS, SOLE_FOREIGN, SOLE_PERSON, SOLE_RU,
                     egrul_fixture, egrul_sole_shareholder, egrul_text)


def test_foreign_participant_across_page_footer():
    card = egrul.parse_extract(egrul_fixture("multon-partners"), "7701215046")
    assert (card.name, card.ogrn, card.opf_code, card.okved) == ('ООО "МУЛТОН ПАРТНЕРС"', "1025202617461", "12300",
                                                                 "11.07.2")
    assert card.founders_foreign == (FounderForeign('"КОКА-КОЛА ЭЙЧБИСИ ХОЛДИНГС БИ.ВИ."', "Королевство Нидерландов",
                                                    "58229906", 100.0, "2006-09-29", False),)
    assert card.founders_ru == () and card.persons_count == 0 and not card.liquidated and not card.restricted
    assert countries.to_iso("Королевство Нидерландов") == "NL"


def test_russian_participant():
    card = egrul.parse_extract(egrul_fixture("baltika"), "7802849641")
    assert card.founders_ru == (FounderRu("7802956097", "1247800082815", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "ВГ ИНВЕСТ"', 100.0,
                                          "2024-12-05", False),)
    assert card.okved == "11.05"


@pytest.mark.parametrize("name, inn, opf", [("vg-invest", "7802956097", "12267"), ("magnit-pao", "2309085638", "12247")])
def test_joint_stock_company_shows_only_register_holder(name, inn, opf):
    card = egrul.parse_extract(egrul_fixture(name), inn)
    assert card.opf_code == opf and card.register_holder
    assert card.founders_ru == () and card.founders_foreign == () and card.persons_count == 0


def test_person_participant_is_only_counted():
    card = egrul.parse_extract(egrul_fixture("person-owner"), "1102062110")
    assert (card.persons_count, card.persons_share, card.founders_ru) == (1, 100.0, ())
    copy = egrul.card_bytes(card).decode("utf-8")
    assert find_leaks([copy], ["ИВАНОВ", "770000000"]) == []


def test_state_participant_and_bodies_acting_for_it():
    card = egrul.parse_extract(egrul_fixture("state-owner"), "7702352454")
    assert card.has_state and card.state_share is None  # процента нет, из номинала доля не считается
    assert card.founders_ru == ()  # Росимущество и Росморречфлот выступают от имени РФ — не участники


def test_two_foreign_participants_with_ordinals():
    card = egrul.parse_extract(egrul_fixture("two-foreign"), "7705034202")
    assert [(f.reg_no, f.share) for f in card.founders_foreign] == [("СНЕ-106.839.680", 1.1157),
                                                                   ("FL-0002.716.798-5", 98.8843)]
    assert [countries.to_iso(f.country_raw) for f in card.founders_foreign] == ["CH", "LI"]


def test_share_as_fraction_inside_nominal_line():
    card = egrul.parse_extract(egrul_fixture("share-fraction"), "4811026470")
    assert card.founders_ru[0].share == 100.0


def test_share_as_simple_fraction_in_singular():
    card = egrul.parse_extract(egrul_fixture("share-simple-fraction"), "9103078693")  # «Размер доли (в простой дроби)»
    assert (card.persons_count, card.persons_share) == (2, 100.0)


def test_liquidated_company_without_inn_in_header():
    text = egrul_fixture("liquidated")
    card = egrul.parse_extract(text, "7724942489")
    assert card.liquidated and card.persons_count == 1
    with pytest.raises(egrul.EgrulError, match="другом юрлице"):
        egrul.parse_extract(text, "7701215046")


def test_synthetic_mixed_participants_and_restricted():
    text = egrul_text("5000000001", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ТЕСТ"', 'ООО "ТЕСТ"', restricted=True,
                      participants=[("person", "Петров Пётр Петрович", "500000000001", 40),
                                    ("ru", "5000000002", "1000000000003", 'ООО "РОДИТЕЛЬ"', 60),
                                    ("fund", "ЗПИФ «ТЕСТ»", None), ("state", "Российская Федерация")])
    card = egrul.parse_extract(text, "5000000001")
    assert card.restricted and card.persons_count == 1 and card.persons_share == 40.0
    assert [f.inn for f in card.founders_ru] == ["5000000002"] and card.funds_count == 1 and card.has_state
    assert find_leaks([egrul.card_bytes(card).decode("utf-8")], PERSON_STRINGS) == []


@pytest.mark.parametrize("kind", ["ru", "foreign"])
def test_restriction_on_one_founder_does_not_hide_another(kind):
    first = (("ru", "5000000002", "1000000000003", 'ООО "РОДИТЕЛЬ"', 60) if kind == "ru" else
             ("foreign", "PARENT LIMITED", "КИПР", "12345", 60))
    text = egrul_text("5000000001", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ТЕСТ"', 'ООО "ТЕСТ"',
                      participants=[first, ("ru", "5000000003", "1000000000004", 'ООО "ДРУГОЙ"', 40)])
    text = text.replace("Размер доли (в процентах) 60", "Размер доли (в процентах) 60. Доступ к сведениям ограничен")
    card = egrul.parse_extract(text, "5000000001")
    founder = card.founders_ru[0] if kind == "ru" else card.founders_foreign[0]
    assert card.restricted and founder.restricted
    assert not card.founders_ru[-1].restricted


def _two_participants(pledge: list[str]) -> str:
    """Два российских участника по 50%; доля второго в залоге (вёрстка — как у настоящих выписок: «hdr:» — заголовок)."""
    lines = ["ВЫПИСКА", "ОГРН 1 0 2 7 7 0 0 0 0 0 0 0 1 ", "ИНН 7 7 0 0 0 0 0 0 0 1 ", "1 2 3"]
    rows = ['Полное наименование на русском языке ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ТЕСТ"',
            "hdr:Сведения об участниках / учредителях юридического лица", "hdr:1",
            "ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000001 01.01.2020", "ОГРН 1000000000002",
            "ИНН 5000000002", 'Полное наименование ООО "ПЕРВЫЙ"', "Размер доли (в процентах) 50",
            "hdr:Сведения об обременении доли участника", "Вид обременения ЗАЛОГ", "hdr:Сведения о залогодержателе",
            "ОГРН 1027700132195", "ИНН 7707083893", 'Полное наименование ПАО "БАНК"', "hdr:2",
            "ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000003 01.01.2021", "ОГРН 1000000000004",
            "ИНН 5000000004", 'Полное наименование ООО "ВТОРОЙ"', "Размер доли (в процентах) 50",
            *pledge, "hdr:Сведения об учете в налоговом органе", "ИНН юридического лица 7700000001"]
    n = 0
    for row in rows:
        if row.startswith("hdr:"):
            lines.append(row[4:])
        else:
            n += 1
            lines.append(f"{n} {row}")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("pledgee", [
    ["hdr:Сведения о залогодержателе - иностранном юридическом лице", "Полное наименование BANK AG",
     "Страна происхождения ШВЕЙЦАРИЯ", "Регистрационный номер CHE-1"],
    ["hdr:Сведения о залогодержателе - физическом лице", "Фамилия Имя Отчество", "ИНН 770000000009"],
], ids=["foreign-pledgee", "person-pledgee"])
def test_pledgee_of_second_participant_is_not_a_participant(pledgee):
    text = _two_participants(["hdr:Сведения об обременении доли участника", "Вид обременения ЗАЛОГ", *pledgee])
    card = egrul.parse_extract(text, "7700000001")
    assert [(f.inn, f.ogrn, f.share) for f in card.founders_ru] == [("5000000002", "1000000000002", 50.0),
                                                                    ("5000000004", "1000000000004", 50.0)]
    assert card.founders_foreign == () and card.persons_count == 0


def _nominal_only(capital: str, first: str, second: str) -> str:
    """Два российских участника с номиналом доли без процента — как у ООО «Лебедянский Холдингс» (5019020514)."""
    rows = ['Полное наименование на русском языке ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ТЕСТ"',
            "hdr:Сведения об уставном капитале / складочном капитале / уставном фонде / паевом фонде",
            "Вид УСТАВНЫЙ КАПИТАЛ", f"Размер (в рублях) {capital}",
            "hdr:Сведения об участниках / учредителях юридического лица", "hdr:1",
            "ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000001 29.09.2008", "ОГРН 1000000000002",
            "ИНН 5000000002", 'Полное наименование ООО "ПЕРВЫЙ"', f"Номинальная стоимость доли (в рублях) {first}",
            "hdr:2", "ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000003 29.09.2008",
            "ОГРН 1000000000004", "ИНН 5000000004", 'Полное наименование ООО "ВТОРОЙ"',
            f"Номинальная стоимость доли (в рублях) {second}",
            "hdr:Сведения об учете в налоговом органе", "ИНН юридического лица 7700000001"]
    lines, n = ["ВЫПИСКА", "ОГРН 1 0 2 7 7 0 0 0 0 0 0 0 1 ", "ИНН 7 7 0 0 0 0 0 0 0 1 ", "1 2 3"], 0
    for row in rows:
        if row.startswith("hdr:"):
            lines.append(row[4:])
        else:
            n += 1
            lines.append(f"{n} {row}")
    return "\n".join(lines) + "\n"


def test_shares_from_nominals_that_add_up_to_charter_capital():
    text = _nominal_only("43592224160.92", "25427344353.06", "18164879807.86")
    card = egrul.parse_extract(text, "7700000001")
    assert [(f.inn, f.share) for f in card.founders_ru] == [("5000000002", 58.33), ("5000000004", 41.67)]


def test_nominals_that_do_not_add_up_give_no_shares():
    # номинал и капитал вносят разные записи и бывают рассогласованы — тогда доля неизвестна, как у «Росморпорта»
    card = egrul.parse_extract(_nominal_only("50000000000", "25427344353.06", "18164879807.86"), "7700000001")
    assert [f.share for f in card.founders_ru] == [None, None]


@pytest.mark.parametrize("full", ['ЗАКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"', 'ОТКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"'])
def test_old_joint_stock_forms_are_non_public(full):
    # ЗАО и ОАО, не переименованные после 2014 года, — АО: акционеры не раскрываются, на бирже — не обязательно
    card = egrul.parse_extract(egrul_text("5000000001", full, 'АО "ТЕСТ"', participants=[]), "5000000001")
    assert card.opf_code == "12267"


@pytest.mark.parametrize("full, opf", [
    ("ИРКУТСКОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО ЭНЕРГЕТИКИ И ЭЛЕКТРИФИКАЦИИ", "12267"),  # форма не в начале названия
    ('НЕПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"', "12267"),  # содержит «ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО»
    ('ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"', "12247"),
    ('МОСКОВСКОЕ ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО «ТЕСТ»', "12247"),
    ('ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "АКЦИОНЕРНОЕ ОБЩЕСТВО ТЕСТ"', "12300"),
    ('АВТОНОМНАЯ НЕКОММЕРЧЕСКАЯ ОРГАНИЗАЦИЯ «АКЦИОНЕРНОЕ ОБЩЕСТВО»', None),  # в кавычках — не форма
])
def test_legal_form_anywhere_in_description_before_quotes(full, opf):
    card = egrul.parse_extract(egrul_text("5000000001", full, "ТЕСТ", participants=[]), "5000000001")
    assert card.opf_code == opf


@pytest.mark.parametrize("sole, ru, foreign, persons", [
    (SOLE_RU, [("7706697347", "5087746073817", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "ЭН+ ГЕНЕРАЦИЯ"', 100.0, "2024-04-23")],
     [], (0, None)),
    (SOLE_FOREIGN, [], [("EN+ HOLDING LIMITED", "КИПР", "НЕ 333642", 100.0, "2024-04-23")], (0, None)),
    (SOLE_PERSON, [], [], (1, 100.0)),
], ids=["ru", "foreign", "person"])
def test_sole_shareholder_section_owns_100_percent(sole, ru, foreign, persons):
    card = egrul.parse_extract(egrul_sole_shareholder(sole), "3800000220")
    assert [(f.inn, f.ogrn, f.name, f.share, f.since) for f in card.founders_ru] == ru
    assert [(f.name, f.country_raw, f.reg_no, f.share, f.since) for f in card.founders_foreign] == foreign
    assert (card.persons_count, card.persons_share) == persons
    assert card.opf_code == "12267" and card.register_holder
    assert find_leaks([egrul.card_bytes(card).decode("utf-8")], PERSON_STRINGS) == []


def test_english_name_short_or_full():
    assert egrul.parse_extract(egrul_sole_shareholder(SOLE_RU), "3800000220").name_en == "IRKUTSKENERGO JSC"
    assert egrul.parse_extract(egrul_fixture("multon-partners"), "7701215046").name_en == 'LLC "MULTON PARTNERS"'
    assert egrul.parse_extract(egrul_fixture("vg-invest"), "7802956097").name_en == "JSC VG INVEST"  # только полное
    # «Полное наименование» участника-иностранца — не английское название самого юрлица
    assert egrul.parse_extract(egrul_fixture("two-foreign"), "7705034202").name_en is None


def test_extract_without_name_is_an_error():
    with pytest.raises(egrul.EgrulError, match="нет наименования"):
        egrul.parse_extract("мусор", "5000000301")


def test_search_keeps_only_companies_and_drops_director():
    candidates = egrul.parse_search(EGRUL_SEARCH_MULTON + EGRUL_SEARCH_SADY)
    assert [(c.inn, c.active) for c in candidates] == [("7701215046", True), ("7724942489", False),
                                                       ("3400000011", True), ("3400000012", True)]
    copy = egrul.search_bytes(EGRUL_SEARCH_MULTON).decode("utf-8")
    assert "Иванов" not in copy and "TOKEN" not in copy and "7701215046" in copy


def test_search_copy_drops_sole_traders():
    # Третья строка — ИП. Даже при неверной пометке «юрлицо» его ИНН отсеивается по длине.
    rows = EGRUL_SEARCH_SADY + [{**EGRUL_SEARCH_SADY[2], "k": "ul"}]
    copy = egrul.search_bytes(rows).decode("utf-8")
    assert find_leaks([copy], PERSON_STRINGS) == []
    assert [r["i"] for r in json.loads(copy)] == ["3400000011", "3400000012"]


def routes(post: dict, rows: list, *, status: dict | None = None) -> dict:
    j = "application/json"
    return {f"{egrul.BASE}/index.html": (200, b"<html></html>", "text/html"),
            f"{egrul.BASE}/": (200, json.dumps(post).encode(), j),
            f"{egrul.BASE}/search-result/": (200, json.dumps({"rows": rows}).encode(), j),
            f"{egrul.BASE}/vyp-request/": (200, b'{"captchaRequired": false}', j),
            f"{egrul.BASE}/vyp-status/": (200, json.dumps(status or {"status": "ready"}).encode(), j),
            f"{egrul.BASE}/vyp-download/": (200, b"%PDF-1.7 fake", "application/pdf")}


def test_company_flow_does_not_touch_disk_cache(tmp_path):
    http = mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_MULTON))
    client = egrul.Egrul(http, pdf_to_text=lambda content: egrul_fixture("multon-partners"))
    card, copy = client.company("7701215046")
    assert card.founders_foreign[0].reg_no == "58229906"
    assert json.loads(copy)["inn"] == "7701215046"
    assert not (tmp_path / "cache" / "http").exists()  # в ответах egrul — ФИО директора


@pytest.mark.parametrize("exact", [False, True])
def test_one_search_can_supply_one_extract_without_a_second_lookup(tmp_path, exact):
    http = mock_http(tmp_path, routes({"t": "S1"}, EGRUL_SEARCH_MULTON))
    client = egrul.Egrul(http, limit=1, pdf_to_text=lambda content: egrul_fixture("multon-partners"))
    if exact:
        client.search_exact("мултон партнерс")
    else:
        client.search("мултон")
    card, copy = client.company("7701215046")
    assert card.inn == "7701215046" and client.used == 1
    assert b"TOKEN-" not in copy and find_leaks([copy.decode()], PERSON_STRINGS) == []
    with pytest.raises(egrul.EgrulLimit):
        client.company("7724942489")
    assert not (tmp_path / "cache" / "http").exists()


def test_failed_search_discards_the_previous_extract_tokens(tmp_path):
    http = mock_http(tmp_path, routes({"t": "S1"}, EGRUL_SEARCH_MULTON))
    client = egrul.Egrul(http, limit=2)
    client.search("мултон")
    client.http = mock_http(tmp_path, routes({"captchaRequired": True}, []))
    with pytest.raises(egrul.EgrulLimit, match="капч"):
        client.search("партнерс")
    with pytest.raises(egrul.EgrulLimit, match="лимит"):
        client.company("7701215046")


def test_captcha_stops_with_limit(tmp_path):
    http = mock_http(tmp_path, routes({"captchaRequired": True}, []))
    with pytest.raises(egrul.EgrulLimit, match="капч"):
        egrul.Egrul(http).search("мултон")


@pytest.mark.parametrize("response", [(404, b"missing", "text/html"),
                                      (200, b'{"captchaRequired": true}', "application/json")])
def test_failed_session_page_does_not_start_search_and_is_retried(tmp_path, response):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/index.html":
            status, body, ctype = response
            return httpx.Response(status, content=body, headers={"content-type": ctype})
        raise AssertionError("search must not run without a session")

    client = egrul.Egrul(Http(tmp_path / "cache", {"default": 0}, transport=httpx.MockTransport(handler)))
    for _ in range(2):
        with pytest.raises(egrul.EgrulError):
            client.search("мултон")
    assert calls.count(("GET", "/index.html")) == 2
    assert not any(method == "POST" for method, _ in calls)


def test_unknown_inn_and_unready_extract(tmp_path):
    http = mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, []))
    with pytest.raises(egrul.EgrulError, match="не найден"):
        egrul.Egrul(http).company("7701215046")
    http = mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_MULTON,
                                      status={"status": "wait"}))
    with pytest.raises(egrul.EgrulError, match="не готова"):
        egrul.Egrul(http).company("7701215046")


def test_limit_per_run(tmp_path):
    http = mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_SADY))
    client = egrul.Egrul(http, limit=1)
    assert len(client.search("сады")[0]) == 2
    with pytest.raises(egrul.EgrulLimit, match="лимит 1"):
        client.search("сады")


def test_exact_search_sets_the_flag_and_refuses_a_partial_listing(tmp_path):
    # «точное соответствие наименования» (nameEq): обычный поиск ищет по любому слову и отдаёт тысячи строк по 20
    posted, found = [], {"rows": EGRUL_SEARCH_MULTON}

    def handler(request):
        if request.method == "POST":
            posted.append(request.content.decode())
            return httpx.Response(200, json={"t": "S1", "captchaRequired": False})
        if request.url.path == "/index.html":
            return httpx.Response(200, text="<html></html>")
        return httpx.Response(200, json=found) if "/search-result/" in request.url.path else httpx.Response(404)

    client = egrul.Egrul(Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler),
                              sleep=lambda s: None))
    assert [c.inn for c in client.search_exact("мултон партнерс")] == ["7701215046", "7724942489"]
    assert "nameEq=on" in posted[0]
    found["rows"] = [{**EGRUL_SEARCH_MULTON[0], "tot": "57"}, EGRUL_SEARCH_MULTON[1]]
    assert client.search_exact("мултон партнерс") is None      # всего 57, на странице две
    found["rows"] = [{k: v for k, v in EGRUL_SEARCH_MULTON[0].items() if k != "tot"}]
    assert client.search_exact("мултон партнерс") is None      # счётчика нет — полноту выдачи не проверить
    found["rows"] = []
    assert client.search_exact("мултон партнерс") == []
    client.search("мултон партнерс")
    assert "nameEq" not in posted[-1]


def test_html_instead_of_json_is_an_error(tmp_path):
    r = routes({"t": "S1", "captchaRequired": False}, [])
    r[f"{egrul.BASE}/"] = (200, b"<html>technical works</html>", "text/html")
    with pytest.raises(egrul.EgrulError, match="не JSON"):
        egrul.Egrul(mock_http(tmp_path, r)).search("мултон")


def test_service_outage_stops_the_step_after_three_failures_in_a_row(tmp_path):
    # «технические работы» всю ночь: не откладывать каждое юрлицо очереди, а остановить шаг, как при капче
    r = routes({"t": "S1", "captchaRequired": False}, [])
    r[f"{egrul.BASE}/"] = (200, b"<html>technical works</html>", "text/html")
    client = egrul.Egrul(mock_http(tmp_path, r))
    for _ in range(egrul.SERVICE_FAILURES_TO_STOP - 1):
        with pytest.raises(egrul.EgrulError) as failed:
            client.search("мултон")
        assert not isinstance(failed.value, egrul.EgrulLimit)
    with pytest.raises(egrul.EgrulLimit, match="подряд"):
        client.search("мултон")


def test_service_outage_blocks_later_steps_sharing_the_client(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(500) if request.method == "POST" else httpx.Response(404)

    with_client = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    client = egrul.Egrul(with_client)
    for _ in range(egrul.SERVICE_FAILURES_TO_STOP):
        with pytest.raises(egrul.EgrulError):
            client.search("марка")
    before = len(calls)
    with pytest.raises(egrul.EgrulLimit):
        client.search("другая марка")
    assert len(calls) == before


def test_pdf_outage_stops_although_search_works(tmp_path):
    r = routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_MULTON)
    r[f"{egrul.BASE}/vyp-download/"] = (502, b"<html>bad gateway</html>", "text/html")
    client = egrul.Egrul(mock_http(tmp_path, r))
    for _ in range(egrul.SERVICE_FAILURES_TO_STOP - 1):
        with pytest.raises(egrul.EgrulError):
            client.company("7701215046")
    with pytest.raises(egrul.EgrulLimit, match="подряд"):
        client.company("7701215046")


def test_unreadable_pdf_counts_as_a_service_failure(tmp_path):
    # «%PDF» в начале, дальше мусор (оборванная загрузка): тоже сбой сервиса — серия останавливает шаг
    client = egrul.Egrul(mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_MULTON)))
    for _ in range(egrul.SERVICE_FAILURES_TO_STOP - 1):
        with pytest.raises(egrul.EgrulError, match="не читается") as failed:
            client.company("7701215046")
        assert not isinstance(failed.value, egrul.EgrulLimit)
    with pytest.raises(egrul.EgrulLimit, match="подряд"):
        client.company("7701215046")


def test_unknown_inn_is_not_a_service_failure(tmp_path):
    client = egrul.Egrul(mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, [])))
    for _ in range(egrul.SERVICE_FAILURES_TO_STOP + 1):
        with pytest.raises(egrul.EgrulError, match="не найден") as failed:
            client.company("7701215046")
        assert not isinstance(failed.value, egrul.EgrulLimit)


def test_json_array_instead_of_object_is_an_error(tmp_path):
    r = routes({"t": "S1", "captchaRequired": False}, [])
    r[f"{egrul.BASE}/search-result/"] = (200, b"[]", "application/json")
    with pytest.raises(egrul.EgrulError, match="не объект"):
        egrul.Egrul(mock_http(tmp_path, r)).search("мултон")


def test_captcha_in_the_middle_of_an_extract(tmp_path):
    http = mock_http(tmp_path, routes({"t": "S1", "captchaRequired": False}, EGRUL_SEARCH_MULTON,
                                      status={"captchaRequired": True}))
    with pytest.raises(egrul.EgrulLimit):
        egrul.Egrul(http).company("7701215046")


@pytest.mark.parametrize("role", ["Субъект РФ", "Муниципальное образование"])
def test_state_role_and_name_before_registration_number(role):
    text = _two_participants([]).replace("ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000003",
        f"Участник / учредитель {role}\n90 Наименование региона Тест\n91 ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 1000000000003")
    card = egrul.parse_extract(text, "7700000001")
    assert card.has_state and card.state_share == 50 and len(card.founders_ru) == 1
