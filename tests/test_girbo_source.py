"""ГИР БО: организация по ИНН, свежий годовой отчёт, PDF пояснений — на обрезанных настоящих ответах
(tests/fixtures/girbo/README.md)."""
import datetime as dt
import json
from pathlib import Path

import pytest

from brands.sources.girbo import BASE, Girbo, GirboError, Report, usable
from fakes import mock_http

FIXTURES = Path(__file__).parent / "fixtures" / "girbo"
SEARCH = f"{BASE}/advanced-search/organizations/search?query=7729101200"
BFO = f"{BASE}/nbo/organizations/7107899/bfo/"
JSON = "application/json"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def girbo(tmp_path, routes) -> Girbo:
    return Girbo(mock_http(tmp_path, routes))


def test_org_id_by_exact_inn_inside_highlight(tmp_path):
    assert girbo(tmp_path, {SEARCH: (200, fixture("search-7729101200.json"), JSON)}).org_id("7729101200") == 7107899


def test_org_id_ignores_other_inns_and_empty_search(tmp_path):
    other = {"content": [{"id": 1, "inn": "<strong>772910120</strong>1"}]}
    assert girbo(tmp_path, {SEARCH: (200, json.dumps(other).encode(), JSON)}).org_id("7729101200") is None
    empty = girbo(tmp_path / "e", {SEARCH: (200, b'{"content": [], "empty": true}', JSON)})
    assert empty.org_id("7729101200") is None


def test_latest_annual_report_with_notes(tmp_path):
    report = girbo(tmp_path, {BFO: (200, fixture("bfo-7107899.json"), JSON)}).latest_report(7107899)
    assert report == Report(2025, 56410954, True)
    assert report.notes_url == f"{BASE}/download/clarification/56410954" and report.period_end == "2025-12-31"


def test_report_without_notes(tmp_path):
    data = json.loads(fixture("bfo-7107899.json"))
    data[-1]["typeCorrections"][0]["correction"]["clarification"] = None
    report = girbo(tmp_path, {BFO: (200, json.dumps(data).encode(), JSON)}).latest_report(7107899)
    assert report == Report(2025, 56410954, False)


def test_no_annual_reports(tmp_path):
    assert girbo(tmp_path, {BFO: (200, b"[]", JSON)}).latest_report(7107899) is None


def test_usable_is_two_years_back():
    today = dt.date(2026, 10, 8)
    assert usable(2025, today) and usable(2024, today) and not usable(2023, today)
    assert usable(2024, dt.date(2026, 1, 15))  # до сдачи отчётности за 2025 год годен отчёт за 2024


@pytest.mark.parametrize("route", [
    (500, b"Internal Server Error", "text/plain"),
    (200, b"<!doctype html><html><div id='root'></div></html>", "text/html"),  # страница приложения вместо JSON
    (200, b'{"content": "x"}', JSON),                                           # неожиданная форма
])
def test_source_failures_are_errors_not_not_found(tmp_path, route):
    with pytest.raises(GirboError):
        girbo(tmp_path, {SEARCH: route}).org_id("7729101200")


def test_report_list_of_unexpected_shape_is_an_error(tmp_path):
    with pytest.raises(GirboError):
        girbo(tmp_path, {BFO: (200, b'{"a": 1}', JSON)}).latest_report(7107899)


def _renamed(data):
    for bfo in data:
        bfo["corrections"] = bfo.pop("typeCorrections")


def _type_as_text(data):
    for bfo in data:
        for tc in bfo["typeCorrections"]:
            tc["type"] = str(tc["type"])


@pytest.mark.parametrize("change", [_renamed, _type_as_text])
def test_changed_report_fields_are_an_error_not_no_reports(tmp_path, change):
    # сменилась форма ответа: без ошибки все АО молча получили бы «годовых отчётов нет»
    data = json.loads(fixture("bfo-7107899.json"))
    change(data)
    with pytest.raises(GirboError):
        girbo(tmp_path, {BFO: (200, json.dumps(data).encode(), JSON)}).latest_report(7107899)


def test_notes_must_be_pdf_and_bypass_the_cache(tmp_path):
    url = f"{BASE}/download/clarification/56410954"
    assert girbo(tmp_path, {url: (200, b"%PDF-1.4 notes", "application/octet-stream")}).download(url) == b"%PDF-1.4 notes"
    assert not (tmp_path / "cache" / "http").exists()  # в пояснениях ФИО — на диск не пишутся
    marked = b"\xef\xbb\xbf\r\n%PDF-1.4 notes"  # перед сигнатурой бывают служебные байты — это всё ещё PDF
    assert girbo(tmp_path / "m", {url: (200, marked, "application/octet-stream")}).download(url) == marked
    with pytest.raises(GirboError, match="не PDF"):
        girbo(tmp_path / "b", {url: (200, b"<html>login</html>", "text/html")}).download(url)
