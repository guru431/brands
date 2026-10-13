"""Файл страниц о владельцах: разбор и проверки с номером записи."""
import pytest

from brands import owner_pages
from brands.owner_pages import OwnerPage, OwnerPagesError

GOOD = '''
[[page]]
org = "ru:7725038124"
url = "https://example.ru/about/"
kind = "company_report"
note = "входит в группу"

[[page]]
org = "xx:CH:CHE-105.909.036"
url = "https://example.com/report.pdf"
kind = "press"
pdf_pages = "45-47"
'''


def test_good_file(tmp_path):
    path = tmp_path / "owner-pages.toml"
    path.write_text(GOOD, encoding="utf-8")
    pages = owner_pages.load(path)
    assert pages == [OwnerPage("ru:7725038124", "https://example.ru/about/", "company_report", None, "входит в группу"),
                     OwnerPage("xx:CH:CHE-105.909.036", "https://example.com/report.pdf", "press", "45-47", "")]
    assert list(owner_pages.by_org(pages)) == ["ru:7725038124", "xx:CH:CHE-105.909.036"]


def test_own_site_marks_a_company_report_page():
    item = {"org": "ru:3800000220", "url": "https://www.irkutskenergo.ru/o-kompanii/", "kind": "company_report"}
    assert owner_pages.parse({"page": [item]})[0].own_site is False
    assert owner_pages.parse({"page": [{**item, "own_site": True}]})[0].own_site is True


def test_text_from_names_the_place_in_a_long_document():
    item = {"org": "xx:NL:58229906", "url": "https://data.fca.org.uk/artefacts/report.zip", "kind": "company_report"}
    assert owner_pages.parse({"page": [item]})[0].text_from is None
    page = owner_pages.parse({"page": [{**item, "text_from": " 2.3 Investments in subsidiaries "}]})[0]
    assert page.text_from == "2.3 Investments in subsidiaries"


def test_subsidiary_of_names_the_group_whose_report_lists_the_org():
    # список дочерних компаний в годовом отчёте группы: владелец в строке не назван — его называет запись
    item = {"org": "ru:7810249327", "url": "https://data.fca.org.uk/artefacts/report.zip", "kind": "company_report"}
    assert owner_pages.parse({"page": [item]})[0].subsidiary_of is None
    group = {"name": " Coca-Cola HBC AG ", "country": "CH"}
    assert owner_pages.parse({"page": [{**item, "subsidiary_of": group}]})[0].subsidiary_of == ("Coca-Cola HBC AG", "CH")


def test_missing_file_means_no_pages(tmp_path):
    assert owner_pages.load(tmp_path / "nope.toml") == []


@pytest.mark.parametrize("item, message", [
    ({"org": "7725038124", "url": "https://a.ru/", "kind": "press"}, "org"),
    ({"org": "ru:7725038124", "url": "http://a.ru/", "kind": "press"}, "https"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "blog"}, "kind"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press", "pdf_pages": "5-3"}, "диапазон"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press", "ulr": "x"}, "неизвестные ключи"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press", "own_site": True}, "own_site"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "company_report", "own_site": "да"}, "own_site"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press",
      "subsidiary_of": {"name": "Группа", "country": "RU"}}, "subsidiary_of"),       # пресса — не отчёт группы
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "company_report",
      "subsidiary_of": "Группа"}, "subsidiary_of"),                                   # нужна и страна
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "company_report",
      "subsidiary_of": {"name": "Группа", "country": "ru"}}, "subsidiary_of"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "company_report", "own_site": True,
      "subsidiary_of": {"name": "Группа", "country": "RU"}}, "subsidiary_of"),       # свой сайт — не отчёт группы
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press", "text_from": " "}, "text_from"),
    ({"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press", "text_from": "две\nстроки"}, "text_from"),
])
def test_each_mistake_names_the_record(item, message):
    ok = {"org": "ru:5000000001", "url": "https://b.ru/", "kind": "press"}
    with pytest.raises(OwnerPagesError, match=f"запись 2.*{message}"):
        owner_pages.parse({"page": [ok, item]})


@pytest.mark.parametrize("org", ["nm:CY:kartessholding", "lei:5299004VWIP4KKKBNQ36"])
def test_orgs_created_without_registry_number_can_be_listed(org):
    # такие id создают сам gaps (владелец без рег. номера) и GLEIF (родитель только с LEI)
    assert owner_pages.parse({"page": [{"org": org, "url": "https://a.com/", "kind": "press"}]})[0].org == org


@pytest.mark.parametrize("text, message", [
    ('[[pages]]\norg = "ru:7725038124"\nurl = "https://a.ru/"\nkind = "press"\n', r"верхнего уровня \['pages'\]"),
    ('[page]\norg = "ru:7725038124"\nurl = "https://a.ru/"\nkind = "press"\n', r"\[\[page\]\]"),
    ('page = ["https://a.ru/"]\n', r"\[\[page\]\]"),
])
def test_file_shape_mistakes_are_named(tmp_path, text, message):
    # опечатка [[pages]] не должна молча давать 0 страниц, [page] — невнятные «ключи ['g','o','r']»
    path = tmp_path / "owner-pages.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(OwnerPagesError, match=message):
        owner_pages.load(path)


def test_same_page_twice_is_an_error():
    item = {"org": "ru:7725038124", "url": "https://a.ru/", "kind": "press"}
    with pytest.raises(OwnerPagesError, match="уже есть"):
        owner_pages.parse({"page": [item, dict(item)]})


def test_broken_toml_is_an_error(tmp_path):
    path = tmp_path / "owner-pages.toml"
    path.write_text("[[page]\norg = ", encoding="utf-8")
    with pytest.raises(OwnerPagesError, match="owner-pages.toml"):
        owner_pages.load(path)
