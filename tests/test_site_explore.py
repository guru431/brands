"""Данные представлений: /explore/data.json, эго-граф бренда, страницы /explore/ и /compare/ (спецификация 2б, 4)."""
import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from brands.site import build, explore, ownermap, pages, scan, tree
from brands.site.data import Data
from sitedata import AG, HOLDINGS, MULTON, NASTY, make_export, namesake_export


@pytest.fixture
def export_dir(con, settings):
    return make_export(con, settings)


def test_explore_rows(d):
    data = explore.explore_data(d)
    rows = {b["id"]: b for b in data["brands"]}
    assert [b["id"] for b in data["brands"]] == sorted(rows)
    assert rows["dobryy"]["lvl"] == "press"  # знак подтверждён по группе: «пресса» — самое слабое звено цепочки
    assert rows["moya-tsena"]["lvl"] == "company_report" and rows["pustoy"]["lvl"] == "none"
    assert rows["temnyy"]["lvl"] == "company_report"  # владелец из одной статьи цепочку не определяет
    assert rows["moya-tsena"]["pl"] == ["magnit"] and rows["dobryy"]["tops"] == [AG]
    assert rows["rich"]["chg"] is None  # первое появление владельца — не смена
    assert data["orgs"][MULTON] == {"n": "ООО «Мултон Партнерс»", "c": "RU", "u": "/company/7701215046/",
                                    "s": "7701215046", "g": AG, "x": False, "i": "7701215046"}
    assert [AG, "chain_end", f"end:public_company@{AG}", None, "registry"] in data["edges"]
    assert data["countries"] == {"CH": "Швейцария", "NL": "Нидерланды", "RU": "Россия"}
    assert not any(e[1] == "sold_in" for e in data["edges"])


def test_last_change_ignores_first_appearance():
    brand = {"history": [{"date": "2026-01-01", "before": [], "after": ["org:a"]},
                         {"date": "2026-09-01", "before": ["org:a"], "after": ["org:b"]}]}
    assert explore.last_change(brand) == "2026-09-01"


def test_offline_answers_agree_across_views(con, settings):
    d = Data.load(namesake_export(con, settings))
    d.brands["rich"]["stale"] = True
    loop = d.brands["petlya"]["chains"][0]
    d.brands["petlya"]["tops"] = []
    d.brands["petlya"]["chains"] = [{**loop, "top": None, "stop_reason": "cycle"}]
    d.orgs[HOLDINGS]["owners"][0].update(share=50.0, control=True)
    d.orgs[HOLDINGS]["owners"].append({"ref": NASTY, "share": 20.0, "level": "registry", "control": False})
    d.groups = {ref: {**group, "brands": [b for b in group["brands"] if b != "petlya"]}
                for ref, group in d.groups.items()}
    d.groups = {ref: group for ref, group in d.groups.items() if group["brands"]}
    catalog = {b["id"]: b for b in explore.explore_data(d)["brands"]}
    graphs = {b: explore.brand_graph(d, d.brands[b]) for b in ("rich", "dobryy", "petlya")}
    answer = pages.brand_page(d, d.brands["rich"], settings.site.base_url)["answer"]
    barcode = scan.scan_index(d)
    assert len(barcode["dobryy"]) == 2 and {len(b["o"]) for b in barcode["dobryy"]} == {0, 1}
    assert graphs["rich"]["chain_meta"][0]["top"] == catalog["rich"]["tops"][0] == AG
    assert graphs["rich"]["answer"]["stale"] == barcode["rich"][0]["s"] == catalog["rich"]["stale"] == answer["stale"]
    assert graphs["rich"]["answer"]["by_maker"] == barcode["rich"][0]["m"] == answer["by_maker"]
    assert graphs["rich"]["shelf"]["juice"]["items"] == d.brands["rich"]["shelf"]["juice"] == 1
    assert "juice" in catalog["rich"]["shelf"] and catalog["rich"]["basis"] == ["manufacturer"]
    assert MULTON in catalog["rich"]["companies"] and AG in catalog["rich"]["companies"]
    assert catalog["petlya"]["incomplete"]
    assert graphs["petlya"]["chain_meta"][0]["stop_reason"] == "cycle"
    assert graphs["petlya"]["chain_meta"][0]["top"] is None and catalog["petlya"]["tops"] == []
    assert NASTY not in catalog["rich"]["companies"]
    scheme = tree.group_tree(d, AG, "rich")
    assert scheme["children"][0]["name"] == d.name(HOLDINGS)
    mapped = {entry["k"]: entry for entry in ownermap.index(ownermap.sheet(d)) if entry["t"] == "b"}
    assert mapped["rich"]["g"] == d.orgs[AG]["slug"] and mapped["petlya"]["g"] is None

    node = shutil.which("node")
    if node:
        source = Path(__file__).resolve().parents[1] / "src/brands/site/static/explore-core.js"
        script = ("const core = require(process.argv[1]);"
                  "const g = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));"
                  "const cases = [core.compare(g.rich, g.dobryy), core.compare(g.petlya, g.petlya)];"
                  "process.stdout.write(JSON.stringify(cases));")
        result = subprocess.run([node, "-e", script, str(source)], input=json.dumps(graphs), encoding="utf-8",
                                capture_output=True, check=True, timeout=7)
        same, cycle = json.loads(result.stdout)
        assert same["kind"] == "top" and same["ref"] == AG and same["byMaker"]
        assert cycle["kind"] == "maker" and cycle["top"] is None


def test_dataset_catches_disagreement_in_fresh_shelf(export_dir):
    from brands import export

    brands = export_dir / "brands.json"
    rows = json.loads(brands.read_text(encoding="utf-8"))
    next(b for b in rows if b["id"] == "rich")["shelf"]["juice"] = 401
    brands.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(export.ExportError, match="количества товаров не совпадают"):
        export.verify(export_dir)


def test_brand_graph_of_dobryy(d):
    g = explore.brand_graph(d, d.brands["dobryy"])
    ids = {n["id"] for n in g["nodes"]}
    assert {"brand:dobryy", "tm:999001", MULTON, HOLDINGS, AG, f"end:public_company@{AG}"} <= ids
    assert {"s": "brand:dobryy", "r": "uses_trademark", "o": "tm:999001", "p": None, "l": "press"} in g["edges"]
    (chain,) = g["chains"]
    assert [s["kind"] for s in chain] == ["trademark", "holder", "owner", "owner", "end"]
    assert chain[-1]["name"] == "Публичная компания, акции обращаются на бирже" and chain[2]["ref"] == HOLDINGS
    node = next(n for n in g["nodes"] if n["id"] == MULTON)
    assert node["g"] == AG and node["u"] == "/company/7701215046/"


def test_brand_graph_answer_agrees_with_card(d):
    """Сравнение показывает те же оговорки, что карточка: дата, «устарело», «по производителю», совместное владение."""
    for brand in d.brands.values():
        g = explore.brand_graph(d, brand)
        card = pages.brand_page(d, brand, "https://ktovladeet.ru")["answer"]
        assert g["answer"] == {k: card[k] for k in pages.answer_basis(brand)} == pages.answer_basis(brand), brand["id"]
        assert [m["start"] for m in g["chain_meta"]] == [c["start"] for c in brand["chains"]]
        assert len(g["chain_meta"]) == len(g["chains"])
    rich, dobryy = explore.brand_graph(d, d.brands["rich"]), explore.brand_graph(d, d.brands["dobryy"])
    assert rich["answer"]["by_maker"] and rich["chain_meta"] == [
        {"start": "manufacturer", "open": False, "top": AG, "stop_reason": None, "conflict": False}]
    assert not dobryy["answer"]["by_maker"] and dobryy["chain_meta"] == [
        {"start": "trademark", "open": False, "top": AG, "stop_reason": None, "conflict": False}]
    assert dobryy["answer"]["as_of"] == "01.10.2026"
    # акционеры АО не раскрываются — цепочка не доведена до конца, общий владелец может быть выше
    assert explore.brand_graph(d, d.brands["moya-tsena"])["chain_meta"][0]["open"]
    assert dobryy["category"] == {"name": d.categories["juice"]["name"], "url": "/category/juice/"}
    assert explore.brand_graph(d, d.brands["pustoy"])["chain_meta"] == []


def test_compare_examples_are_built_from_data(d):
    # Rich уходит в воду: у группы Coca-Cola HBC AG марки в двух нишах, в воде — два верхних владельца
    d.brands["rich"]["categories"] = ["water"]
    examples = explore.compare_examples(d)
    assert examples == explore.compare_examples(d)  # детерминированно
    hrefs = [e["href"] for e in examples]
    # в группе вперёд марка с цепочкой от знака («Добрый»)
    assert hrefs[0] == "/compare/#a=dobryy&b=rich"
    assert examples[0]["note"].startswith("Одна группа — Coca-Cola HBC AG, разные ниши:")
    water = [e for e in examples if "разные верхние владельцы" in e["note"]]
    assert water and {water[0]["a"], water[0]["b"]} == {"Rich", "Моя цена"}
    assert len(hrefs) == len(set(hrefs)) <= 4


def test_brand_graph_shows_unconfirmed_owner_one_step_up(d):
    g = explore.brand_graph(d, d.brands["temnyy"])
    assert {"s": NASTY, "r": "owner", "o": AG, "p": None, "l": "unconfirmed"} in g["edges"]


@pytest.mark.slow  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_build_writes_explore_compare_and_graphs(export_dir, settings):
    counts = build.build(export_dir, settings.site)
    out = settings.site.out_dir
    for name in ("explore/index.html", "explore/data.json", "compare/index.html", "brand/dobryy/graph.json"):
        assert (out / name).is_file(), name
    page = (out / "explore" / "index.html").read_text(encoding="utf-8")
    assert all(name in page for name in ("Добрый", "Моя цена", "Пустой", "Тёмный", "Петля", "Rich"))
    assert counts["explore_kb"] >= 1
    assert json.loads((out / "brand" / "dobryy" / "graph.json").read_text(encoding="utf-8"))["brand"] == "dobryy"


@pytest.mark.slow  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_compare_is_noindex_and_explore_is_in_sitemap(export_dir, settings):
    site = dataclasses.replace(settings.site, public=True)
    build.build(export_dir, site)
    out = site.out_dir
    assert '<meta name="robots" content="noindex, follow">' in (out / "compare" / "index.html").read_text("utf-8")
    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "https://ktovladeet.ru/explore/" in sitemap and "/compare/" not in sitemap


@pytest.mark.slow  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_explore_and_compare_pages_load_their_scripts(export_dir, settings, monkeypatch):
    # примеры пар — ссылки, которые работают и без JS
    examples = [{"href": "/compare/#a=dobryy&b=rich", "a": "Добрый", "b": "Rich", "note": "Одна группа"}]
    monkeypatch.setattr(explore, "compare_examples", lambda d: examples)
    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    explore_page = (out / "explore" / "index.html").read_text(encoding="utf-8")
    compare_page = (out / "compare" / "index.html").read_text(encoding="utf-8")
    version = build.assets_version(build.HERE / "static")
    for script in ("explore-core.js", "graph.js", "explore.js"):
        assert f'<script src="/static/{script}?v={version}" defer></script>' in explore_page
    for script in ("explore-core.js", "graph.js", "compare.js"):
        assert f'<script src="/static/{script}?v={version}" defer></script>' in compare_page
    assert 'id="explore-static"' in explore_page and 'id="compare-app" hidden' in compare_page
    assert '<a href="/compare/#a=dobryy&amp;b=rich">«Добрый» и «Rich»</a>' in compare_page and "Одна группа" in compare_page


def test_conflicting_chain_is_flagged_in_scan_compare_and_filters(d):
    brand = d.brands["rich"]
    brand["chains"][0]["conflict"] = True
    brand["indirect"] = True
    entry = scan.scan_index(d)["rich"][0]
    assert entry["cf"] and not entry["o"]
    graph = explore.brand_graph(d, brand)
    assert graph["chain_meta"][0]["conflict"] and graph["answer"]["conflict"]
    row = next(b for b in explore.explore_data(d)["brands"] if b["id"] == "rich")
    assert row["conflict"] and row["indirect"]
