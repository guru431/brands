import hashlib
import json

import pytest

from brands import export, resolve, store
from sitedata import make_export


def add(con, subject, relation, obj, kind, publisher, tag, **kw):
    sid = store.add_source(con, url=f"https://{publisher}/{tag}", kind=kind, publisher=publisher,
                           content=f"{publisher}{tag}".encode())
    llm = kind == "press"
    store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=sid,
                    method="llm" if llm else "parser", quote="sha256:t" if llm else None, **kw)


@pytest.fixture
def graph(con, settings):
    store.upsert_brand(con, "Добрый", "juice")
    store.upsert_brand(con, "Пустой", "water")
    for org in (store.Org(id="ru:7701215046", name="ООО «Мултон Партнерс»", kind="ru", inn="7701215046",
                          country="RU"),
                store.Org(id="xx:NL:58229906", name="Coca-Cola HBC Holdings B.V.", kind="foreign", country="NL"),
                store.Org(id="xx:CH:1", name="Coca-Cola HBC AG", kind="foreign", country="CH")):
        store.upsert_org(con, org)
    con.execute("INSERT INTO tm_registry(reg_no, actual, card_url, dataset_version, holder_inn) "
                "VALUES ('999001', 1, 'https://www1.fips.ru/x', 'v', '7701215046')")
    add(con, "brand:dobryy", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p1")
    add(con, "brand:pustoy", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p2")
    add(con, "brand:dobryy", "manufacturer", "org:ru:7701215046", "retailer", "magnit.ru", "p1")
    add(con, "brand:dobryy", "uses_trademark", "tm:999001", "press", "brands.example.ru", "d")
    add(con, "tm:999001", "holder", "org:ru:7701215046", "registry", "rospatent", "csv")
    add(con, "org:ru:7701215046", "owner", "org:xx:NL:58229906", "registry", "egrul", "m", share_exact=100.0)
    add(con, "org:xx:NL:58229906", "owner", "org:xx:CH:1", "registry", "gleif", "nl")
    add(con, "org:xx:CH:1", "chain_end", "end:persons", "registry", "gleif", "ch")
    assert resolve.run(con, settings).status == "ok"
    return con


def load(settings, name):
    return json.loads((settings.export_dir / name).read_text(encoding="utf-8"))


def test_export_writes_contract_files(graph, settings):
    counts = export.run(graph, settings)
    assert counts["brands"] == 2 and counts["orgs"] == 3
    for name in ("meta.json", "brands.json", "orgs.json", "groups.json", "categories.json", "trademarks.json",
                 "edges.json", "sources.json", "changes.json", "dataset/brands.csv", "dataset/orgs.csv",
                 "dataset/edges.csv", "dataset/sources.csv", "dataset/LICENSE.txt"):
        assert (settings.export_dir / name).is_file(), name


def test_brand_card_chain(graph, settings):
    export.run(graph, settings)
    brands = {b["id"]: b for b in load(settings, "brands.json")}
    dobryy = brands["dobryy"]
    (chain,) = dobryy["chains"]
    assert [s["kind"] for s in chain["steps"]] == ["trademark", "holder", "owner", "owner", "end"]
    assert chain["steps"][2]["share"] == 100.0 and chain["steps"][-1]["ref"] == "end:persons"
    assert dobryy["tops"] == ["org:xx:CH:1"] and dobryy["indexable"] and dobryy["as_of"] == "2026-10-08"
    assert dobryy["trademarks"] == [{"ref": "tm:999001", "level": "press"}]
    assert brands["pustoy"]["chains"] == [] and not brands["pustoy"]["indexable"]


def test_orgs_groups_and_sources(graph, settings):
    export.run(graph, settings)
    orgs = {o["id"]: o for o in load(settings, "orgs.json")}
    assert orgs["org:xx:NL:58229906"]["owners"][0]["ref"] == "org:xx:CH:1"
    assert orgs["org:xx:CH:1"]["children"] == ["org:xx:NL:58229906"]
    assert orgs["org:ru:7701215046"]["trademarks"] == ["tm:999001"]
    groups = {g["org"]: g for g in load(settings, "groups.json")}
    assert groups["org:xx:CH:1"]["by_category"] == {"juice": ["dobryy"]}
    used = {s["id"] for s in load(settings, "sources.json")}
    referenced = {sid for e in load(settings, "edges.json") for sid in e["sources"]}
    assert used == referenced
    csv_text = (settings.export_dir / "dataset" / "brands.csv").read_text(encoding="utf-8")
    assert "dobryy" in csv_text and "Coca-Cola HBC AG" in csv_text


def test_unconfirmed_holder_does_not_replace_maker_or_imply_private_label(con, settings):
    store.upsert_brand(con, "Тест", "juice")
    for inn, name in (("7701215046", "Завод"), ("2310031475", "Сеть")):
        store.upsert_org(con, store.Org(f"ru:{inn}", name, "ru", inn=inn))
    add(con, "brand:test", "manufacturer", "org:ru:7701215046", "retailer", "magnit.ru", "test")
    add(con, "brand:test", "uses_trademark", "tm:1", "registry", "marks", "test")
    add(con, "tm:1", "holder", "org:ru:2310031475", "press", "news.example", "one")
    build = resolve.run(con, settings)
    data = export.collect(con, settings, build.build_id)
    brand, = data["brands"]
    assert brand["chains"][0]["start"] == "manufacturer" and brand["tops"] == ["org:ru:7701215046"]
    assert not brand["private_label_of"] and data["trademarks"][0]["holder"] is None
    assert not any(org["trademarks"] for org in data["orgs"])
    # В старой сборке основание и вершина могли быть записаны до проверки уровня правообладателя.
    con.execute("UPDATE top_owner SET start_kind='trademark', tops=?", (json.dumps(["org:ru:2310031475"]),))
    old, = export.collect(con, settings, build.build_id)["brands"]
    assert old["chains"] == brand["chains"] and old["tops"] == brand["tops"]


def test_generic_brand_created_earlier_is_not_exported(graph, settings):
    store.upsert_brand(graph, "Вода минеральная", "water")  # создан до того, как слово попало в конфиг
    add(graph, "brand:voda-mineralnaya", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p3")
    assert resolve.run(graph, settings).status == "ok"
    export.run(graph, settings)
    assert "voda-mineralnaya" not in {b["id"] for b in load(settings, "brands.json")}
    # и его связей нет: иначе ребро ссылалось бы на бренд, которого в выгрузке нет, и проверка остановила бы сайт
    assert not [e for e in load(settings, "edges.json") if e["subject"] == "brand:voda-mineralnaya"]
    export.verify(settings.export_dir)


def test_changes_skip_held_builds(graph, settings):
    held = graph.execute("INSERT INTO build(created_at, status, stats) VALUES ('t', 'held', '{}')").lastrowid
    graph.execute("INSERT INTO change_log(build_id, entity, change) VALUES (?, 'top:brand:dobryy', 'changed')", (held,))
    assert resolve.run(graph, settings).status == "ok"
    export.run(graph, settings)
    assert all(c["build"] != held for c in load(settings, "changes.json"))


def test_export_needs_accepted_build(con, settings):
    with pytest.raises(RuntimeError, match="resolve"):
        export.run(con, settings)


def test_chain_goes_through_the_half_owned_subsidiary_of_a_group(con, settings):
    # список дочерних компаний из отчёта группы: звено с долей 50% — контроль (resolve.consolidated)
    report = "https://data.fca.org.uk/artefacts/NSM/report.zip"
    store.upsert_brand(con, "Добрый", "juice")
    store.upsert_org(con, store.Org(id="ru:7810249327", name='АО "МУЛТОН"', kind="ru", inn="7810249327"))
    store.upsert_org(con, store.Org(id="nm:CH:cocacolahbcag", name="Coca-Cola HBC AG", kind="foreign", country="CH"))
    add(con, "brand:dobryy", "manufacturer", "org:ru:7810249327", "retailer", "magnit.ru", "p1")
    sid = store.add_source(con, url=report, kind="company_report", publisher="fca.org.uk", content=b"note 15")
    store.add_claim(con, subject="org:ru:7810249327", relation="owner", obj="org:nm:CH:cocacolahbcag",
                    source_id=sid, method="llm", quote="sha256:t", share_exact=50.0)
    settings.owner_pages_path.write_text(f"""[[page]]
org = "ru:7810249327"
url = "{report}"
kind = "company_report"
subsidiary_of = {{ name = "Coca-Cola HBC AG", country = "CH" }}
""", encoding="utf-8")
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    (dobryy,) = load(settings, "brands.json")
    (chain,) = dobryy["chains"]
    assert dobryy["tops"] == ["org:nm:CH:cocacolahbcag"] and chain["top"] == "org:nm:CH:cocacolahbcag"
    assert [(s["kind"], s["share"]) for s in chain["steps"]] == [("manufacturer", None), ("owner", 50.0)]
    assert chain["joint"] is False
    orgs = {o["id"]: o for o in load(settings, "orgs.json")}
    assert orgs["org:ru:7810249327"]["top"] == "org:nm:CH:cocacolahbcag"


def test_conflicting_controllers_are_not_joint_ownership(con, settings):
    # две страницы называют разных владельцев больше половины — противоречие источников, а не совместное владение
    store.upsert_brand(con, "Добрый", "juice")
    store.upsert_org(con, store.Org(id="ru:7810249327", name='АО "МУЛТОН"', kind="ru", inn="7810249327"))
    for org in ("nm:CH:old", "nm:CH:new"):
        store.upsert_org(con, store.Org(id=org, name=org, kind="foreign", country="CH"))
    add(con, "brand:dobryy", "manufacturer", "org:ru:7810249327", "retailer", "magnit.ru", "p1")
    add(con, "org:ru:7810249327", "owner", "org:nm:CH:old", "press", "a.example.com", "x", share_exact=100.0)
    add(con, "org:ru:7810249327", "owner", "org:nm:CH:old", "press", "b.example.com", "x", share_exact=100.0)
    add(con, "org:ru:7810249327", "owner", "org:nm:CH:new", "press", "c.example.com", "y", share_exact=100.0)
    add(con, "org:ru:7810249327", "owner", "org:nm:CH:new", "press", "d.example.com", "y", share_exact=100.0)
    assert resolve.run(con, settings).stats["control_conflicts"] == 1
    export.run(con, settings)
    (dobryy,) = load(settings, "brands.json")
    (chain,) = dobryy["chains"]
    assert chain["top"] == "org:ru:7810249327" and chain["joint"] is False
    assert chain["conflict"]
    from brands import owner_queue
    from brands.site import build, pages
    from brands.site.data import Data

    data = Data.load(settings.export_dir)
    writer = build._Writer(data, settings.site, settings.site.out_dir)
    brand = pages.brand_page(data, data.brands["dobryy"], settings.site.base_url)
    assert "Источники расходятся" in brand["chains"][0]["steps"][-1]["name"]
    writer.page("company.html", pages.company_page(data, data.orgs[chain["top"]], settings.site.base_url))
    page = (settings.site.out_dir / "company/7810249327/index.html").read_text(encoding="utf-8")
    assert "Источники расходятся" in page
    review = owner_queue.review_priorities(con, settings)
    assert "/brand/dobryy/#edge-" not in review
    for target in ("org:nm:CH:old", "org:nm:CH:new"):
        key = resolve.edge_id(f"org:ru:7810249327|owner|{target}")
        assert f"/company/7810249327/#edge-{key}" in review and f'id="edge-{key}"' in page


def test_namesake_key_is_exported_without_section(con, settings):
    # у тёзок ключ названия общий: по нему сканер находит обе марки
    export_dir = make_export(con, settings)
    con.execute("INSERT INTO brand_alias(alias_norm, brand_id) VALUES ('dobryy@dairy', 'pustoy')")
    export.run(con, settings)
    brands = {b["id"]: b for b in json.loads((export_dir / "brands.json").read_text(encoding="utf-8"))}
    assert brands["pustoy"]["aliases"] == ["dobryy", "pustoy"] and brands["dobryy"]["aliases"] == ["dobryy"]


def manifest(settings) -> dict:
    return json.loads((settings.export_dir / "dataset" / "manifest.json").read_text(encoding="utf-8"))


def test_dataset_manifest_describes_files(graph, settings):
    """Паспорт датасета: версия схемы, даты, лицензия, по каждому файлу — SHA-256, строки и колонки со значениями."""
    from brands.site import text

    export.run(graph, settings)
    m = manifest(settings)
    assert m["schema"] == export.DATASET_SCHEMA == 1 and m["build_id"] == 1
    assert (m["data_date"], m["shelf_date"], m["chains_checked"]) == (
        "2026-10-08", None, {"from": "2026-10-08", "to": "2026-10-08"})
    assert m["license"]["name"] == "CC BY 4.0" and m["license"]["sources"] == export.ATTRIBUTION
    dataset = settings.export_dir / "dataset"
    files = {f["name"]: f for f in m["files"]}
    assert set(files) == {"brands.csv", "orgs.csv", "edges.csv", "sources.csv", "shelf.csv", "categories.csv", "changes.csv", "LICENSE.txt"}
    for name, f in files.items():
        body = (dataset / name).read_bytes()
        assert (f["sha256"], f["bytes"]) == (hashlib.sha256(body).hexdigest(), len(body)), name
        if name.endswith(".csv"):
            lines = body.decode("utf-8").splitlines()
            assert f["rows"] == len(lines) - 1 and [c["name"] for c in f["columns"]] == lines[0].split(","), name
    edges = {c["name"]: c for c in files["edges.csv"]["columns"]}
    assert set(edges["relation"]["values"]) == set(store.RELATIONS)
    assert edges["level"]["values"] == text.LEVELS and edges["source_ids"]["list"] is True
    assert m["end_codes"] == {code: text.END_LABELS[code] for code in store.END_CODES}
    assert {c["name"]: c for c in files["sources.csv"]["columns"]}["kind"]["values"].keys() == set(store.SOURCE_KINDS)
    rules = " ".join(m["rules"])
    assert "Производитель — не владелец" in rules and "поровну" in rules and "договорённость" in rules
    assert "generated_at" not in json.dumps(m) and m["compatibility"]["breaking"]
    before = (dataset / "manifest.json").read_bytes()
    export.run(graph, settings)
    assert (dataset / "manifest.json").read_bytes() == before  # та же сборка — те же байты


def test_verify_accepts_intact_export(graph, settings):
    export.run(graph, settings)
    export.verify(settings.export_dir)


def _edit_json(export_dir, name, change):
    path = export_dir / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("name, change, message", [
    ("edges", lambda es: es[0].update(object="org:ru:0000000000"), "неизвестный объект org:ru:0000000000"),
    ("edges", lambda es: es[0].update(subject="brand:nope"), "неизвестный субъект brand:nope"),
    ("edges", lambda es: next(e for e in es if e["relation"] == "chain_end").update(object="end:aliens"),
     "неизвестный объект end:aliens"),
    ("edges", lambda es: es[0].update(sources=[9999]), "источник 9999"),
    ("edges", lambda es: es[0].update(level=""), "пустое поле level"),
    ("brands", lambda bs: bs[0]["chains"][0]["steps"][0].update(sources=[9999]), "источник 9999"),
    ("orgs", lambda os: os[0].update(name=""), "пустое поле name"),
    ("sources", lambda ss: ss[0].update(url=None), "пустое поле url"),
])
def test_verify_rejects_broken_references_and_empty_fields(graph, settings, name, change, message):
    export.run(graph, settings)
    _edit_json(settings.export_dir, name, change)
    with pytest.raises(export.ExportError, match=message):
        export.verify(settings.export_dir)


def test_invalid_dataset_keeps_a_bounded_sample_of_row_errors(graph, settings):
    export.run(graph, settings)
    dataset = settings.export_dir / "dataset"
    metadata = manifest(settings)
    edges = next(f for f in metadata["files"] if f["name"] == "edges.csv")
    path = dataset / edges["name"]
    header = path.read_bytes().splitlines()[0]
    invalid = b",unknown," + b"," * (len(edges["columns"]) - 3)
    content = header + b"\n" + (invalid + b"\nmissing-columns\n") * 500
    path.write_bytes(content)
    edges.update(rows=1000, sha256=hashlib.sha256(content).hexdigest(), bytes=len(content))
    metadata["dataset_id"] = export._dataset_id(metadata["files"])
    (dataset / export.MANIFEST).write_text(json.dumps(metadata), encoding="utf-8")
    errors = export._check_dataset(dataset)
    assert 0 < len(errors) <= 21
    assert "пустое поле subject" in errors[0] and "'unknown' нет среди values" in errors[1]
    assert any("неверное число ячеек" in e for e in errors)
    with pytest.raises(export.ExportError, match="первые 20"):
        export.verify(settings.export_dir)


def test_verify_rejects_dataset_that_does_not_match_manifest(graph, settings):
    export.run(graph, settings)
    dataset = settings.export_dir / "dataset"
    original = (dataset / "edges.csv").read_bytes()
    (dataset / "edges.csv").write_bytes(original + b"x,owner,y,,registry,,2026-10-08,1\r\n")
    with pytest.raises(export.ExportError, match="edges.csv: SHA-256"):
        export.verify(settings.export_dir)
    (dataset / "edges.csv").write_bytes(original)
    (dataset / "extra.csv").write_text("a\n", encoding="utf-8")
    with pytest.raises(export.ExportError, match="extra.csv: файла нет в manifest.json"):
        export.verify(settings.export_dir)


def test_privacy_gate_covers_flat_files_and_json(graph, settings):
    export.run(graph, settings)
    for name in ("changes.json", "dataset/sources.csv"):
        path = settings.export_dir / name
        before = path.read_bytes()
        path.write_bytes(before + b"\n123456789012")
        with pytest.raises(export.ExportError, match="ИНН физлица"):
            export.verify(settings.export_dir)
        path.write_bytes(before)


@pytest.mark.slow
def test_combined_control_in_the_export_and_site(con, settings):
    from brands.site import build

    store.upsert_brand(con, "Тест", "juice")
    for n in "1234":
        store.upsert_org(con, store.Org(f"xx:CH:{n}", f"Group {n}", "foreign", country="CH"))
    add(con, "brand:test", "manufacturer", "org:xx:CH:1", "retailer", "magnit.ru", "test")
    for child, parent, share in [(1, 2, 30), (1, 3, 25), (2, 4, 80), (3, 4, 100)]:
        add(con, f"org:xx:CH:{child}", "owner", f"org:xx:CH:{parent}", "registry", "gleif", str(child), share_exact=share)
    assert resolve.run(con, settings).stats["combined_control"] == {"org:xx:CH:1": "org:xx:CH:4"}
    export.run(con, settings)
    brand = load(settings, "brands.json")[0]
    assert brand["tops"] == ["org:xx:CH:4"] and len(brand["chains"][0]["steps"][1]["combined"]) == 2
    assert build.build(settings.export_dir, settings.site)["map_missing"] == 0
    assert "Суммарный контроль" in (settings.site.out_dir / "brand/test/index.html").read_text(encoding="utf-8")
