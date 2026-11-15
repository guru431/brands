"""Сквозной тест: «Добрый» с полки «Магнита» до Coca-Cola HBC AG (спецификация, раздел 2) на синтетических данных.
Без поисковиков: производитель с этикетки, подтверждённый реестром деклараций → ЕГРЮЛ → GLEIF → страница о владельце из
config/owner-pages.toml."""
import json

import pytest

from brands import db, export, resolve
from brands.owner_pages import OwnerPage
from brands.persons import find_leaks
from brands.site import build
from brands.sources.gleif import LeiRecord, Parent
from brands.steps import foreign, gaps, manufacturers, owners, shelf
from fakes import FakeEgrul, FakeGleif, FakeLlm, mock_http
from samples import (LEI_AG, LEI_BV, LISTED_ANSWER, PAGE_LISTED, PERSON_STRINGS, declare_pair, egrul_fixture,
                     magnit_routes)

AG_ID = "org:xx:CH:CHE-000.000.001"
REPORT = "https://www.coca-colahellenic.com/en/investors/"


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_dobryy_chain_end_to_end(con, settings, tmp_path):
    routes = magnit_routes({"/product/1-dobryy": dict(sku="1", name="Сок Добрый яблоко 1 л", brand="Добрый",
                                                      manufacturer="ООО «Мултон Партнерс»")})
    shelf.run(con, mock_http(tmp_path, routes), settings)

    declare_pair(con, "dobryy", "ООО «Мултон Партнерс»", "7701215046")  # сверка с реестром деклараций
    egrul = FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")})
    manufacturers.run(con, egrul, settings)
    owners.run(con, egrul, settings)

    bv = LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")
    ag = LeiRecord(LEI_AG, "Coca-Cola HBC AG", "CH", "CHE-000.000.001")
    foreign.run(con, FakeGleif(records={("58229906", "NL"): bv},
                               parents={LEI_BV: Parent(ag, None), LEI_AG: Parent(None, "NON_CONSOLIDATING")}),
                settings)

    pages_http = mock_http(tmp_path / "pages", {REPORT: (200, f"<p>{PAGE_LISTED}</p>".encode(), "text/html")})
    gaps.run(con, pages_http, FakeLlm(claims=[LISTED_ANSWER]), settings,
             [OwnerPage(AG_ID[4:], REPORT, "company_report", None, "")])

    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)

    brands = {b["id"]: b for b in json.loads((settings.export_dir / "brands.json").read_text(encoding="utf-8"))}
    dobryy = brands["dobryy"]
    assert dobryy["tops"] == [AG_ID]
    (chain,) = dobryy["chains"]
    assert chain["start"] == "manufacturer"
    assert [s["kind"] for s in chain["steps"]] == ["manufacturer", "owner", "owner", "end"]
    assert chain["steps"][-1]["ref"] == "end:public_company" and chain["steps"][-1]["level"] == "company_report"
    assert dobryy["indexable"]

    build.build(settings.export_dir, settings.site)
    card = (settings.site.out_dir / "brand" / "dobryy" / "index.html").read_text(encoding="utf-8")
    assert "Coca-Cola HBC AG" in card and "Публичная компания" in card

    texts = db.dump_text(con)
    texts += [p.read_text(encoding="utf-8") for p in settings.export_dir.rglob("*") if p.is_file()]
    texts += [p.read_text(encoding="utf-8") for p in settings.site.out_dir.rglob("*")
              if p.is_file() and p.suffix in (".html", ".json", ".xml", ".txt", ".csv")]
    texts += [p.read_text(encoding="utf-8", errors="replace") for p in (settings.cache_dir / "copies").rglob("*.bin")]
    assert find_leaks(texts, PERSON_STRINGS) == []
