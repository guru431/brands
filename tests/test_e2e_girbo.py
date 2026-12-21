"""Сквозной тест 2Б: производитель с полки «Магнита» — АО, чьи акционеры не раскрыты в ЕГРЮЛ; пояснения ГИР БО
называют акционера; его выписка ведёт к верхнему владельцу (синтетика, кроме выписки «Мултон Партнерс»)."""
import json

from brands import db, export, ocr, resolve
from brands.persons import find_leaks
from brands.sources.girbo import Report
from brands.steps import girbo, manufacturers, owners, shelf
from fakes import FakeEgrul, FakeGirbo, FakeLlm, mock_http
from samples import PERSON_STRINGS, declare_pair, egrul_fixture, egrul_text, magnit_catalog, magnit_routes

REPORT = Report(2025, 77, True)
QUOTE = "акционером Общества является ООО «Мултон Партнерс» (ИНН 7701215046) с долей 100%"
NOTES = "1.6. Состав акционеров общества. По состоянию на 31.12.2025 " + QUOTE + ". Директор — Петров Пётр Петрович."
HOLDER = {"role": "direct", "object_type": "company", "object_name": "ООО «Мултон Партнерс»", "object_country": "RU",
          "object_inn": "7701215046", "share": 100, "quote": QUOTE}


def test_girbo_continues_a_closed_joint_stock_company(con, settings, tmp_path, monkeypatch):
    shelf.run(con, mock_http(tmp_path, magnit_routes()), magnit_catalog(settings))
    declare_pair(con, "moy", "ООО «Сады Придонья»", "3400000011")  # сверка с реестром деклараций
    egrul = FakeEgrul(companies={
        "3400000011": egrul_text("3400000011", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "САДЫ ПРИДОНЬЯ"', 'АО "САДЫ ПРИДОНЬЯ"',
                                 register_holder=True),
        "7701215046": egrul_fixture("multon-partners")})
    manufacturers.run(con, egrul, settings)
    owners.run(con, egrul, settings)
    assert [o["id"] for o in girbo.target_orgs(con)] == ["ru:3400000011"]

    monkeypatch.setattr(ocr, "page_texts", lambda pdf, **kwargs: ([NOTES], 1))
    notes = FakeGirbo(orgs={"3400000011": 9}, reports={9: REPORT}, pdfs={REPORT.notes_url: b"%PDF-1.4"})
    assert girbo.run(con, notes, FakeLlm(holders=[HOLDER]), settings)["claims"] == 1
    owners.run(con, egrul, settings)  # выписка нового звена: участник — нидерландский холдинг

    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    brands = {b["id"]: b for b in json.loads((settings.export_dir / "brands.json").read_text(encoding="utf-8"))}
    moy = brands["moy"]
    assert moy["tops"] == ["org:xx:NL:58229906"]
    (chain,) = moy["chains"]
    assert [(s["kind"], s["level"]) for s in chain["steps"][:3]] == [  # производитель подтверждён реестром деклараций
        ("manufacturer", "registry"), ("owner", "company_report"), ("owner", "registry")]
    texts = db.dump_text(con) + [p.read_text(encoding="utf-8") for p in settings.export_dir.rglob("*") if p.is_file()]
    assert find_leaks(texts, PERSON_STRINGS) == []
