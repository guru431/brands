import json
from pathlib import Path

import httpx
import pytest

from brands.http import FetchError
from brands.sources import gleif
from fakes import mock_http
from samples import GLEIF_AG_PARENT, GLEIF_BV, GLEIF_EXCEPTION, LEI_AG, LEI_BV, gleif_record

JSON = "application/vnd.api+json"
FIXTURES = Path(__file__).parent / "fixtures" / "gleif"


def search_url(field: str, name: str) -> str:
    """Префикс адреса поиска: Gleif.search добавляет page[size] после фильтра."""
    return str(httpx.URL(f"{gleif.API}/lei-records", params={field: name}))


def api(tmp_path, extra=None):
    routes = {
        f"{gleif.API}/lei-records?filter": (200, json.dumps(GLEIF_BV).encode(), JSON),
        f"{gleif.API}/lei-records/{LEI_BV}/direct-parent": (200, json.dumps(GLEIF_AG_PARENT).encode(), JSON),
        f"{gleif.API}/lei-records/{LEI_AG}/direct-parent": (404, b"{}", JSON),
        f"{gleif.API}/lei-records/{LEI_AG}/direct-parent-reporting-exception":
            (200, json.dumps(GLEIF_EXCEPTION).encode(), JSON),
    }
    routes.update(extra or {})
    return gleif.Gleif(mock_http(tmp_path, routes))


def test_find_by_registration_number(tmp_path):
    record, _, url = api(tmp_path).find(reg_no="58229906", country="NL")
    assert record == gleif.LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")
    assert "registeredAs" in url


def test_cyrillic_lookalikes_in_registration_number_are_latinised(tmp_path):
    # ЕГРЮЛ пишет швейцарский номер кириллицей «СНЕ-…»: GLEIF знает его только латиницей
    latin = str(httpx.URL(f"{gleif.API}/lei-records", params={"filter[entity.registeredAs]": "CHE-106.839.680"}))
    frito = {"data": [gleif_record("PWC31S4B80T0G46KYK03", "Frito-Lay Trading Company (Europe) GmbH", "CH",
                                   "CHE-106.839.680")]}
    client = api(tmp_path, {f"{gleif.API}/lei-records?filter": (200, b'{"data": []}', JSON),
                            latin: (200, json.dumps(frito).encode(), JSON)})
    record, _, url = client.find(reg_no="СНЕ-106.839.680", country="CH")
    assert record is not None and record.lei == "PWC31S4B80T0G46KYK03"
    assert url.startswith(latin)
    assert gleif.latin_lookalikes("НЕ 333642 в 28163 АВЕКМНОРСТХУ") == "HE 333642 b 28163 ABEKMHOPCTXY"


def test_parent_and_reporting_exception(tmp_path):
    client = api(tmp_path)
    parent, _, _ = client.parent(LEI_BV)
    assert parent.record.lei == LEI_AG and parent.exception is None
    parent, _, url = client.parent(LEI_AG)
    assert parent.record is None and parent.exception == "NON_CONSOLIDATING" and url.endswith("exception")


def test_no_parent_and_no_exception_is_data_not_a_failure(tmp_path):
    # 404 на оба запроса — так GLEIF отвечает, когда у записи нет ни родителя, ни исключения
    client = api(tmp_path, {f"{gleif.API}/lei-records/{LEI_AG}/direct-parent-reporting-exception": (404, b"{}", JSON)})
    assert client.parent(LEI_AG)[0] == gleif.Parent(None, None)


@pytest.mark.parametrize("failing", ["direct-parent", "direct-parent-reporting-exception"])
def test_parent_failure_is_fetch_error(tmp_path, failing):
    # не-200, кроме 404, — сбой источника: иначе шаг foreign опубликовал бы «дальше не прослежено» на неделю
    client = api(tmp_path, {f"{gleif.API}/lei-records/{LEI_AG}/{failing}": (403, b"{}", JSON)})
    with pytest.raises(FetchError):
        client.parent(LEI_AG)


def test_find_failure_is_fetch_error(tmp_path):
    client = api(tmp_path, {f"{gleif.API}/lei-records?filter": (403, b"{}", JSON)})
    with pytest.raises(FetchError):
        client.find(reg_no="58229906", country="NL")


def test_ambiguous_find_returns_none(tmp_path):
    two = {"data": [gleif_record("A" * 20, "X", "NL"), gleif_record("B" * 20, "X", "NL")]}
    client = api(tmp_path, {f"{gleif.API}/lei-records?filter": (200, json.dumps(two).encode(), JSON)})
    assert client.find(name="X")[0] is None


@pytest.mark.parametrize("legal, label", [
    ("SANPELLEGRINO S.P.A", "Sanpellegrino"),
    ("Peter Mertes KG", "Peter Mertes"),
    ("THE COCA-COLA COMPANY", "The Coca-Cola Company"),
    ("Zuegg GmbH & Co KG", "Zuegg"),
    ("CODORNIU S.A.", "Codorniu"),
    ("BOHEMIA HEALING MARIENBAD WATERS a.s.", "Bohemia Healing Marienbad Waters"),
    ("LOTTE CHILSUNG BEVERAGE Co., Ltd.", "Lotte Chilsung Beverage"),
    ("Knjaz Miloš AD", "Knjaz Milos"),  # a.d. — сербское акционерное общество (GLEIF, 2026-10-10)
])
def test_name_key_drops_legal_forms(legal, label):
    assert gleif.name_key(legal) == gleif.name_key(label) != ""


def test_name_key_keeps_other_words_and_can_be_empty():
    assert gleif.name_key("Atlantic Droga Kolinska, Živilska industrija, d.o.o.") != gleif.name_key("Droga Kolinska")
    assert gleif.name_key("롯데칠성음료(주)") == "" and gleif.name_key("Company Ltd.") == ""


def test_search_merges_legal_name_and_fulltext_without_duplicates(tmp_path):
    coca = (FIXTURES / "search-coca-cola.json").read_bytes()
    name = "The Coca-Cola Company"
    client = gleif.Gleif(mock_http(tmp_path, {search_url("filter[entity.legalName]", name): (200, coca, JSON),
                                              search_url("filter[fulltext]", name): (200, coca, JSON)}))
    records = client.search(name)
    assert [(r.country, r.registered_as, r.lei_status) for r in records] == [
        ("AU", "90641933027", "LAPSED"), ("US", "88529", "ISSUED"), ("US", None, "ISSUED")]
    assert all(r.entity_status == "ACTIVE" for r in records)


def test_search_failure_is_fetch_error(tmp_path):
    client = gleif.Gleif(mock_http(tmp_path, {f"{gleif.API}/lei-records?filter": (400, b"{}", JSON)}))
    with pytest.raises(FetchError):
        client.search("Zuegg")


def test_search_answer_not_json_is_fetch_error(tmp_path):
    # страница обслуживания с кодом 200 — сбой источника (повтор), а не падение всего шага manufacturers
    client = gleif.Gleif(mock_http(tmp_path, {f"{gleif.API}/lei-records?filter": (200, b"<html>maintenance</html>",
                                                                                 "text/html")}))
    with pytest.raises(FetchError):
        client.search("Zuegg")


def test_other_names_and_latin_name():
    kr = gleif.parse_records(json.loads((FIXTURES / "search-lotte-chilsung.json").read_text("utf-8")))[0]
    assert kr.names == ("롯데칠성음료(주)", "LOTTE CHILSUNG BEVERAGE Co., Ltd.") and kr.lei_status == "LAPSED"
    assert gleif.latin_name(kr) == "LOTTE CHILSUNG BEVERAGE Co., Ltd."
    nestle = gleif.LeiRecord("X" * 20, "Nestlé S.A.", "CH", None, names=("Nestlé S.A.", "Nestle Products"))
    assert gleif.latin_name(nestle) == "Nestlé S.A."  # латиница с диакритикой — тоже латиница


def test_sole_proprietor_category_marks_a_person():
    # GLEIF выдаёт LEI и предпринимателям: entity.category SOLE_PROPRIETOR, юридическое название — имя человека
    item = {"attributes": {"lei": "X" * 20, "entity": {"legalName": {"name": "Hans Muster"}, "category": "SOLE_PROPRIETOR",
                                                        "legalAddress": {"country": "DE"}, "status": "ACTIVE"},
                           "registration": {"status": "ISSUED"}}}
    person = gleif.parse_records({"data": [item]})[0]
    assert person.category == "SOLE_PROPRIETOR" and gleif.is_person(person)
    kr = gleif.parse_records(json.loads((FIXTURES / "search-lotte-chilsung.json").read_text("utf-8")))[0]
    assert not gleif.is_person(kr)


def test_new_fields_do_not_change_record_equality():
    plain = gleif.LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")
    assert plain == gleif.LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906",
                                    names=("x",), entity_status="ACTIVE", lei_status="ISSUED")


def test_overbroad_query_cannot_prove_uniqueness(tmp_path):
    result = {**GLEIF_BV, "meta": {"pagination": {"lastPage": gleif.MAX_PAGES + 1}}}
    client = api(tmp_path, {f"{gleif.API}/lei-records?filter": (200, json.dumps(result).encode(), JSON)})
    row, _, url = client.find(reg_no="58229906")
    assert row is None and "page%5Bsize%5D=50" in url
    with pytest.raises(FetchError):
        client.parent("../invalid")
    with pytest.raises(FetchError):
        gleif.parse_records({"data": [gleif_record(LEI_BV, "Example", "../NL")]})


def test_next_link_is_bounded_even_without_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(gleif, "MAX_PAGES", 1)
    result = {**GLEIF_BV, "links": {"next": "?page=2"}}
    client = api(tmp_path, {f"{gleif.API}/lei-records?filter": (200, json.dumps(result).encode(), JSON)})
    assert client.find(reg_no="58229906")[0] is None
