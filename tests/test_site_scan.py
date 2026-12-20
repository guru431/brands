"""Сканер штрихкода (/scan/): индекс брендов для сверки с ответом Open Food Facts, страница, пункт меню."""
import json
import re
from pathlib import Path

import pytest

from brands.norm import match_key
from brands.site import pages, scan, text
from brands.site.data import Data
from sitedata import make_export, namesake_export

PAIRS = json.loads((Path(__file__).parent / "js" / "match-key.json").read_text(encoding="utf-8"))


@pytest.fixture
def export_dir(con, settings):
    return make_export(con, settings)


def test_match_key_examples_shared_with_the_script():
    # те же примеры проверяет tests/js/scan-core.test.js: ключ в браузере обязан совпадать с ключом индекса
    assert len(PAIRS) > 20
    for name, key in PAIRS:
        assert match_key(name) == key, name


def test_index_maps_every_spelling_key_to_the_brand_and_its_owners(export_dir):
    d = Data.load(export_dir)
    d.brands["dobryy"]["aliases"] = ["dobryy", "dobry"]  # вариант написания из [brand_variants] — второй ключ
    index = scan.scan_index(d)
    assert index["dobryy"] == index["dobry"] == [{
        "n": "Добрый", "u": "/brand/dobryy/", "c": ["Соки, нектары, морсы"],
        "o": [["Coca-Cola HBC AG", "/group/ch-che-000-000-001/"]],
        "a": text.ru_date(d.brands["dobryy"]["as_of"]), "s": False, "m": False, "j": False}]
    assert index["pustoy"][0]["o"] == []  # владелец не установлен
    assert set(index) == {key for b in d.brands.values() for key in b["aliases"]}


def test_index_carries_the_same_basis_as_the_brand_card(export_dir):
    # короткий ответ сканера и карточка бренда: одна дата «по данным на», одно «устарело», одно «по производителю»,
    # одно «совместное владение»
    d = Data.load(export_dir)
    d.brands["dobryy"]["stale"] = True
    d.brands["dobryy"]["chains"][0]["joint"] = True
    index = scan.scan_index(d)
    assert index["moyatsena"][0]["m"] is True  # цепочка от производителя с этикетки
    assert index["dobryy"][0]["s"] is True and index["dobryy"][0]["j"] is True
    for b in d.brands.values():
        answer = pages.brand_page(d, b, "https://example.org")["answer"]
        entry = next(e for e in index[b["aliases"][0]] if e["u"] == d.brand_url(b["id"]))
        assert ((entry["a"], entry["s"], entry["m"], entry["j"])
                == (answer["as_of"], answer["stale"], answer["by_maker"], answer["joint"])), b["id"]


def test_namesakes_share_their_key_in_the_index(con, settings):
    index = scan.scan_index(Data.load(namesake_export(con, settings)))
    assert [(e["n"], e["u"]) for e in index["dobryy"]] == [("Добрый (напитки)", "/brand/dobryy/"),
                                                           ("Добрый (молочные продукты)", "/brand/pustoy/")]


def test_scan_page_asks_before_any_request_and_names_the_source(site_out):
    out = site_out
    page = (out / "scan" / "index.html").read_text(encoding="utf-8")
    assert "<h1 class=\"page-title\">Сканер штрихкода</h1>" in page
    # согласие и инструмент скрыты, пока скрипт не решит, что показать; без скрипта — объяснение
    assert '<div class="scan-consent" data-consent hidden>' in page and "<div data-tool hidden>" in page
    assert "<noscript>" in page
    assert "увидит штрихкод и ваш IP-адрес" in page and "Понятно, включить сканер" in page
    # камеру можно выключить, согласие — отозвать (scan.js ищет эти кнопки по data-атрибутам)
    assert '<button class="btn" type="button" data-camera-stop>Выключить камеру</button>' in page
    assert '<button class="link" type="button" data-revoke>Отозвать согласие</button>' in page
    # счётчик — отметки в журнале своего веб-сервера: пустой файл, который запрашивает scan.js; на странице сказано
    assert (out / "scan" / "hit.txt").read_bytes() == b"" and "считаем только" in page
    assert 'href="https://world.openfoodfacts.org/"' in page
    assert 'href="https://opendatacommons.org/licenses/odbl/1-0/"' in page and "Open Database License" in page
    scripts = page.split("</main>", 1)[1]
    assert re.search(r'<script src="/static/scan-core\.js\?v=\w+" defer></script>\s*'
                     r'<script src="/static/scan\.js\?v=\w+" defer></script>', scripts)
    assert json.loads((out / "scan" / "brands.json").read_text(encoding="utf-8"))["dobryy"][0]["n"] == "Добрый"
    home = (out / "index.html").read_text(encoding="utf-8")
    assert '<a class="btn scan-link" href="/scan/">Штрихкод</a>' in home
    assert '<a class="btn scan-link" href="/scan/" aria-current="page">Штрихкод</a>' in page


def test_site_data_itself_carries_nothing_from_open_food_facts(site_out):
    # датасет под CC BY 4.0: из OFF (ODbL) в выгрузку и датасет ничего не попадает — только подпись на странице
    out = site_out
    for path in list((out / "data").iterdir()) + [out / "search.json", out / "scan" / "brands.json"]:
        assert "openfoodfacts" not in path.read_text(encoding="utf-8").lower(), path
    assert "Open Food Facts" in (out / "about" / "index.html").read_text(encoding="utf-8")
