"""Сборка сайта на синтетической выгрузке: файлы, индексация, ссылки, детерминизм, экранирование, утечки."""
import dataclasses
import datetime as dt
import json
import re
from html import unescape
from pathlib import Path

import pytest

from brands import clock, db, export, resolve, store
from brands.persons import find_leaks
from brands.site import build, pages
from brands.site.data import Data
from sitedata import AG, MAGNIT, NASTY_NAME, add, make_export, namesake_export

HREF_RE = re.compile(r'(?:href|src)="(/[^"#?]*)')


@pytest.fixture
def export_dir(con, settings):
    return make_export(con, settings)


def site_with(settings, **changes):
    return dataclasses.replace(settings.site, **changes)


def html(out: Path, path: str) -> str:
    return (out / path.lstrip("/") / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("n, shown", [(3, "ещё 1 источник"), (7, "ещё 5 источников"), (23, "ещё 21 источник"),
                                      (24, "ещё 22 источника")])
def test_hidden_sources_are_counted_in_russian(n, shown):
    # раньше склонение задавалось порогами в шаблоне: «ещё 21 источников»
    macro = build._env().from_string('{% from "_macros.html" import sources %}{{ sources(items) }}')
    page = macro.render(items=[{"publisher": "egrul", "url": None, "date": "", "more": 0, "archived": False}] * n)
    assert f"<summary>{shown}</summary>" in page


@pytest.mark.integration  # Полная запись всех страниц: под нагрузкой >1 с
def test_build_writes_pages(export_dir, settings):
    counts = build.build(export_dir, site_with(settings, public=False))
    out = settings.site.out_dir
    for path in ("/", "/brand/dobryy/", "/company/7701215046/", "/group/ch-che-000-000-001/", "/category/juice/",
                 "/changes/", "/methodology/", "/data/", "/about/"):
        assert (out / path.lstrip("/") / "index.html").is_file(), path
    for name in ("404.html", "robots.txt", ".htaccess", "sitemap.xml", "search.json", "changes/rss.xml",
                 "static/site.css", "static/search.js", "static/vendor/minisearch-7.1.2.js", "data/brands.csv",
                 "data/LICENSE.txt", "data/manifest.json"):
        assert (out / name).is_file(), name
    assert counts["brands"] == 6 and counts["public"] == 0


def test_brand_card_reads_without_js(site_out):
    page = html(site_out, "/brand/dobryy/")
    body = page.split("<main>", 1)[1].split("</main>", 1)[0]
    assert "<script" not in body
    assert "Coca-Cola HBC AG" in body and "Публичная компания, акции обращаются на бирже" in body
    assert "Кому принадлежит «Добрый»" in page and 'class="badge lvl-registry"' in body
    temnyy = html(site_out, "/brand/temnyy/")
    assert 'class="dashed"' in temnyy and "Не исследовано" in temnyy


def test_closed_site_is_noindex_everywhere(site_out):
    out = site_out
    for page in out.rglob("*.html"):
        assert '<meta name="robots" content="noindex, nofollow">' in page.read_text(encoding="utf-8"), page
    assert "Disallow: /" in (out / "robots.txt").read_text(encoding="utf-8")
    htaccess = (out / ".htaccess").read_text(encoding="utf-8")
    assert "Require valid-user" in htaccess and "AuthUserFile /etc/brands/site.htpasswd" in htaccess
    assert 'X-Robots-Tag "noindex, nofollow"' in htaccess
    assert "AddType text/javascript .js" in htaccess and "AddCharset utf-8 .css .csv .js .json .txt .xml" in htaccess
    assert 'ExpiresByType text/javascript "access plus 1 day"' in htaccess
    assert "<url>" not in (out / "sitemap.xml").read_text(encoding="utf-8")
    home = html(out, "/")
    assert home.split("<title>", 1)[1].split("</title>", 1)[0].count("Кто владеет") == 1
    about = html(out, "/about/")  # адрес не задан: про форму в звеньях сказано, письма нет
    assert "Ошибка в этом звене?" in about and "mailto:" not in about


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_public_site_indexes_only_strong_pages(export_dir, settings):
    site = site_with(settings, public=True, contact_email="errors@ktovladeet.ru")
    build.build(export_dir, site)
    out = site.out_dir
    about = html(out, "/about/")
    assert "Ошибка в этом звене?" in about and 'href="mailto:errors@ktovladeet.ru"' in about
    assert "noindex" not in html(out, "/brand/dobryy/")
    assert '<meta name="robots" content="noindex, follow">' in html(out, "/brand/pustoy/")
    htaccess = (out / ".htaccess").read_text(encoding="utf-8")
    assert "Require valid-user" not in htaccess and "X-Robots-Tag" not in htaccess
    assert "Sitemap: https://ktovladeet.ru/sitemap.xml" in (out / "robots.txt").read_text(encoding="utf-8")
    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "<loc>https://ktovladeet.ru/brand/dobryy/</loc><lastmod>2026-10-01</lastmod>" in sitemap
    # lastmod бренда — самая свежая проверка звеньев: производитель Rich добавлен во второй сборке
    assert "<loc>https://ktovladeet.ru/brand/rich/</loc><lastmod>2026-10-08</lastmod>" in sitemap
    assert "/brand/pustoy/" not in sitemap and "<loc>https://ktovladeet.ru/</loc>" in sitemap
    assert "/changes/" not in sitemap  # журнал — noindex по спецификации 2а, раздел 4
    assert '<meta name="robots" content="noindex, follow">' in html(out, "/changes/")


def test_closed_site_needs_htpasswd(export_dir, settings):
    with pytest.raises(ValueError, match="htpasswd_path"):
        build.build(export_dir, site_with(settings, public=False, htpasswd_path=""))


def broken_links(out: Path) -> list[str]:
    broken = []
    for page in out.rglob("*.html"):
        for target in HREF_RE.findall(page.read_text(encoding="utf-8")):
            file = out / target.lstrip("/") / "index.html" if target.endswith("/") else out / target.lstrip("/")
            if not file.is_file():
                broken.append(f"{page.relative_to(out)} → {target}")
    return broken


def test_internal_links_resolve(site_out):
    assert broken_links(site_out) == []


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_category_removed_from_config_leaves_no_broken_links(con, settings):
    export_dir = make_export(con, settings)
    removed = dataclasses.replace(settings, categories={c: value for c, value in settings.categories.items() if c != "water"})
    export.run(con, removed)
    build.build(export_dir, removed.site)
    assert broken_links(settings.site.out_dir) == []


@pytest.mark.integration  # Две полные сборки и сравнение файлов: под нагрузкой >1 с
def test_same_export_gives_same_bytes(export_dir, settings, tmp_path):
    build.build(export_dir, settings.site, tmp_path / "a")
    build.build(export_dir, settings.site, tmp_path / "b")
    a = {p.relative_to(tmp_path / "a"): p.read_bytes() for p in (tmp_path / "a").rglob("*") if p.is_file()}
    b = {p.relative_to(tmp_path / "b"): p.read_bytes() for p in (tmp_path / "b").rglob("*") if p.is_file()}
    assert a == b


@pytest.mark.integration  # Два полных цикла выгрузки/сайта и сравнение всех файлов: >1 с
def test_nightly_build_without_changes_gives_same_bytes(con, settings, tmp_path):
    """Новая сборка через сутки на тех же данных: built_at другой, а файлы сайта те же — rsync ничего не переносит."""
    export_dir = make_export(con, settings)
    build.build(export_dir, settings.site, tmp_path / "a")
    clock.set_now(clock.now() + dt.timedelta(days=1))
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    build.build(export_dir, settings.site, tmp_path / "b")
    a = {p.relative_to(tmp_path / "a"): p.read_bytes() for p in (tmp_path / "a").rglob("*") if p.is_file()}
    b = {p.relative_to(tmp_path / "b"): p.read_bytes() for p in (tmp_path / "b").rglob("*") if p.is_file()}
    assert [k for k in a if a[k] != b.get(k)] == [] and a.keys() == b.keys()
    assert "Данные обновлены 08.10.2026" in html(tmp_path / "b", "/")


def test_all_brands_link_needs_group_page(export_dir, settings, tmp_path):
    d = Data.load(export_dir)
    del d.orgs[AG]  # группа в выгрузке есть, а юрлица нет — страница группы не собирается
    d.groups[AG]["brands"] += [f"x{i}" for i in range(20)]
    ctx = pages.brand_page(d, d.brands["dobryy"], settings.site.base_url)
    assert ctx["same_owner"][0]["total"] == 22 and ctx["same_owner"][0]["group"]["url"] is None
    build._Writer(d, settings.site, tmp_path).page("brand.html", ctx)
    page = html(tmp_path, "/brand/dobryy/")
    assert 'href="None"' not in page and "всего 22" in page


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_external_links_only_http(export_dir, settings):
    sources = json.loads((export_dir / "sources.json").read_text(encoding="utf-8"))
    for s in sources:
        s["url"] = "javascript:alert(1)" if s["publisher"] == "egrul" else s["url"]
    (export_dir / "sources.json").write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
    marks = json.loads((export_dir / "trademarks.json").read_text(encoding="utf-8"))
    for t in marks:
        t["card_url"] = " JavaScript:alert(2)"
    (export_dir / "trademarks.json").write_text(json.dumps(marks, ensure_ascii=False), encoding="utf-8")
    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    for page in out.rglob("*"):
        if page.suffix in (".html", ".json"):
            assert "javascript:" not in page.read_text(encoding="utf-8").lower(), page
    assert "ЕГРЮЛ, 01.10.2026" in html(out, "/brand/dobryy/")  # источник подписан, только без ссылки
    assert "№ 999001" in html(out, "/company/7701215046/")


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_methodology_uses_stale_days_from_settings(con, settings):
    settings = dataclasses.replace(settings, stale_days=45)
    build.build(make_export(con, settings), settings.site)
    page = html(settings.site.out_dir, "/methodology/")
    assert "дольше 45 дней" in page and "60 дней" not in page


def test_methodology_names_girbo(site_out):
    assert "ГИР БО" in html(site_out, "/methodology/")


def test_names_are_escaped(site_out):
    out = site_out
    for page in out.rglob("*.html"):
        assert "<script>alert(1)</script>" not in page.read_text(encoding="utf-8"), page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html(out, "/company/7800000002/")
    index = json.loads((out / "search.json").read_text(encoding="utf-8"))
    assert NASTY_NAME in {doc["n"] for doc in index}  # в JSON название как есть: поиск выводит его через textContent


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_site_has_no_person_leaks(export_dir, settings, con):
    build.build(export_dir, settings.site)
    texts = [p.read_text(encoding="utf-8") for p in settings.site.out_dir.rglob("*")
             if p.is_file() and p.suffix in (".html", ".json", ".xml", ".txt", ".csv")]
    assert find_leaks(texts + db.dump_text(con)) == []


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_site_builds_from_export_without_chains(con, settings):
    store.upsert_brand(con, "Пустой", "water")
    add(con, "brand:pustoy", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p")
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    assert build.build(settings.export_dir, settings.site)["brands"] == 1
    out = settings.site.out_dir
    home = (out / "index.html").read_text(encoding="utf-8")
    assert "Например" not in home and "Последние изменения" not in home
    assert "Цепочка владения пока не построена" in html(out, "/brand/pustoy/")
    data = json.loads((out / "explore" / "data.json").read_text(encoding="utf-8"))
    assert data["orgs"] == {} and data["edges"] == [] and [b["lvl"] for b in data["brands"]] == ["none"]
    graph = json.loads((out / "brand" / "pustoy" / "graph.json").read_text(encoding="utf-8"))
    assert graph["chains"] == [] and [n["id"] for n in graph["nodes"]] == ["brand:pustoy"]
    ids = (out / "report" / "ids.txt").read_text(encoding="utf-8")
    assert ids == "build=1\n" + resolve.edge_id("brand:pustoy|sold_in|retailer:magnit") + "\n"


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_rebuild_replaces_stale_files(export_dir, settings):
    out = settings.site.out_dir
    (out / "brand" / "gone").mkdir(parents=True)
    (out / "brand" / "gone" / "index.html").write_text("old", encoding="utf-8")
    leftover = out.with_name(out.name + ".new")
    leftover.mkdir()
    (leftover / "junk.txt").write_text("x", encoding="utf-8")
    build.build(export_dir, settings.site)
    assert not (out / "brand" / "gone").exists() and not leftover.exists()
    assert (out / "brand" / "dobryy" / "index.html").is_file()


def test_rss_lists_changes(site_out):
    rss = (site_out / "changes" / "rss.xml").read_text(encoding="utf-8")
    assert rss.count("<item>") == 3
    assert "<title>«Rich» · Группа изготовителя по этикетке — Coca-Cola HBC AG. Сведений о переходе прав нет.</title>" in rss
    assert "<pubDate>Thu, 08 Oct 2026 00:00:00 GMT</pubDate>" in rss


VENDOR_SHA256 = {
    "minisearch-7.1.2.js": "950840cd816f696c3a1bdde9770d71046ca16272409b7b8d0e75013aaa694800",
    "cytoscape-3.34.3.min.js": "5f3b5b529546d5af1fc5628590af033b74511a5b6f789f5f4682845863228b91",
    "cytoscape-dagre-4.0.1.min.js": "ec671a41d2bfcac580352e2997797793949e3489cecaf347fc48670d4bd456b0",
}


def test_vendor_files_are_byte_exact():
    import hashlib

    vendor = Path(build.HERE) / "static" / "vendor"
    assert {name: hashlib.sha256((vendor / name).read_bytes()).hexdigest() for name in VENDOR_SHA256} == VENDOR_SHA256
    assert {"LICENSE-cytoscape.txt", "LICENSE-cytoscape-dagre.txt", "LICENSE-dagre.txt"} <= {p.name for p in vendor.iterdir()}


def test_brand_card_has_graph_hooks(site_out):
    page = html(site_out, "/brand/dobryy/")
    assert 'data-graph="/brand/dobryy/graph.json"' in page and '<p class="chain-actions" hidden></p>' in page
    assert '<script src="/static/card.js?v=' in page.split("</main>", 1)[1]


def test_new_pages_and_assets(site_out):
    out = site_out
    for name in ("companies/index.html", "static/ui.js", "static/favicon.svg"):
        assert (out / name).is_file(), name
    home = html(out, "/")
    assert re.search(r'<script src="/static/ui\.js\?v=\w+"></script>', home.split("</head>", 1)[0])
    assert 'rel="icon" href="/static/favicon.svg"' in home and 'id="matrix"' in home and 'id="niches"' in home
    assert "Крупные владельцы" in home and 'class="matrix"' in home
    companies = html(out, "/companies/")
    assert companies.index("Coca-Cola HBC AG") < companies.index("ПАО «Магнит»")


def test_shelf_share_is_never_called_market_share(site_out):
    out = site_out
    for page in out.rglob("*.html"):
        assert "доля рынка" not in page.read_text(encoding="utf-8").lower(), page
    for path in ("/", "/companies/", "/group/ch-che-000-000-001/", "/category/juice/", "/category/drinks/"):
        assert "а не доля продаж" in html(out, path), path
    methodology = html(out, "/methodology/")
    assert "Доля полки" in methodology and "без названия бренда" in methodology  # что не входит в знаменатель
    assert "за 45 дней до последнего обхода" in methodology  # срок из выгрузки: meta.shelf_fresh_days
    # поиск знаков в интернете удалён 2026-10-09 (без поисковиков); пробелы закрывают страницы из owner-pages.toml
    assert "ищется на открытых страницах" not in methodology and "подобраны вручную" in methodology


def test_group_page_lists_all_brands_and_scheme(site_out):
    page = html(site_out, "/group/ch-che-000-000-001/")
    assert 'href="/brand/dobryy/"' in page and 'href="/brand/rich/"' in page
    assert '<svg class="tree"' in page and 'class="tree-list"' in page and "№ 1 из 1" in page


def test_brand_page_market_blocks(site_out):
    page = html(site_out, "/brand/dobryy/")
    assert "3 товара из 4" in page and "Место в группе" in page and 'class="n-hl"' in page
    assert "Место в группе" not in html(site_out, "/brand/pustoy/")


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_site_without_shelf_items_has_no_market_blocks(con, settings):
    store.upsert_brand(con, "Пустой", "water")
    add(con, "brand:pustoy", "sold_in", "retailer:magnit", "retailer", "magnit.ru", "p")
    assert resolve.run(con, settings).status == "ok"
    export.run(con, settings)
    build.build(settings.export_dir, settings.site)
    out = settings.site.out_dir
    home = html(out, "/")
    assert 'class="matrix"' not in home and "Крупные владельцы" not in home and 'id="categories"' in home
    assert "<h2>Доли полки</h2>" not in html(out, "/category/water/")
    # якорей #matrix и #niches на такой главной нет — меню и крошки на них не ссылаются; меню ведёт на /shelf/
    for page in (home, html(out, "/category/water/")):
        assert 'href="/#matrix"' not in page and 'href="/#niches"' not in page and 'href="/shelf/"' in page
    assert 'href="/#categories"' in html(out, "/category/water/")
    shelf = html(out, "/shelf/")  # без товаров — только каталог разделов и ниш, без матрицы и долей
    assert 'class="matrix"' not in shelf and "а не доля продаж" not in shelf and 'href="/category/water/"' in shelf
    assert "<h1>Компании</h1>" in html(out, "/companies/")
    owner_map = html(out, "/map/")  # без товаров на карте нет ни долей, ни пояснения к ним
    assert "а не доля продаж" not in owner_map and 'class="note"' not in owner_map and "Пустой" in owner_map


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_site_with_owners_but_without_shelf_items(con, settings):
    """Цепочки и владельцы есть, товаров нет ни у кого: сайт собирается в запасном виде, без делений на ноль."""
    export_dir = make_export(con, settings)
    con.execute("DELETE FROM shelf_item")
    export.run(con, settings)
    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    home = html(out, "/")
    assert 'class="matrix"' not in home and 'id="categories"' in home and "Например" in home
    assert "<h2>Доли полки</h2>" not in html(out, "/category/juice/") and "Coca-Cola HBC AG" in html(out, "/category/juice/")
    group = html(out, "/group/ch-che-000-000-001/")
    assert "Где сильна" not in group and 'href="/brand/dobryy/"' in group
    assert "На полке" not in html(out, "/brand/dobryy/") and "Coca-Cola HBC AG" in html(out, "/companies/")
    assert broken_links(out) == []


def block(page: str, heading: str) -> str:
    """Блок страницы (<section>…</section>), в котором стоит этот заголовок."""
    start = page.rindex("<section", 0, page.index(heading))
    return page[start:page.index("</section>", start)]


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_every_block_with_shares_explains_shelf_share(export_dir, settings):
    """Спецификация сайта 3, критерий 3: пояснение стоит у каждого блока с долями, а не одно на страницу."""
    path = export_dir / "brands.json"
    brands = json.loads(path.read_text(encoding="utf-8"))
    rich = next(b for b in brands if b["id"] == "rich")
    rich["tops"] = [AG, MAGNIT]
    rich["chains"] += next(b for b in brands if b["id"] == "moya-tsena")["chains"]
    path.write_text(json.dumps(brands, ensure_ascii=False), encoding="utf-8")
    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    note = "а не доля продаж"
    brand = html(out, "/brand/dobryy/")
    assert note in block(brand, "<h3>На полке") and note in block(brand, "<h3>Владельцы в нише")
    group = html(out, "/group/2309085638/")
    for heading in ("Где сильна", "Все марки группы", "Соседи по нишам"):
        assert note in block(group, heading), heading
    drinks = html(out, "/category/drinks/")
    for heading in ("<h2>Кто где преобладает", "<h2>Доли полки", "<h2>Ниши раздела"):
        assert note in block(drinks, heading), heading
    for page in (group, drinks, html(out, "/category/juice/")):  # цифры над блоками — тоже доли
        after_kpis = page.split('<div class="kpis">', 1)[1]
        assert note in after_kpis[:after_kpis.index("<section")]


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_niche_page_shows_sample_and_warns_before_shares(export_dir, settings):
    """Блок «Выборка»: магазины, дата обхода и дата проверки цепочек раздельно, не рынок России; неполный обход и
    смена состава выборки — пояснение до долей. Ниша без итогов обхода (база до них) собирается с «итогов ещё нет»."""
    path = export_dir / "categories.json"
    cats = json.loads(path.read_text(encoding="utf-8"))
    for c in cats:
        if c["id"] == "juice":
            c["coverage"].update(crawled_at="2026-10-05", full_at="2026-09-01", partial=True, listed=10,
                                 listed_prev_full=20, shops=[{"code": "992301", "name": "Краснодар, Юг", "complete": True},
                                                             {"code": "996307", "name": "Самара, Поволжье", "complete": False}])
    path.write_text(json.dumps(cats, ensure_ascii=False), encoding="utf-8")
    build.build(export_dir, settings.site)
    juice = html(settings.site.out_dir, "/category/juice/")
    sample = block(juice, "<h2>Выборка")
    assert "Краснодар, Юг" in sample and '<span class="partial">Самара, Поволжье (не дочитан)</span>' in sample
    assert "последнее наблюдение — 01.10.2026. Последний обход — 05.10.2026. Полный обход — 01.09.2026" in sample and "01.10.2026" in sample
    assert "а не весь рынок России" in sample and "4 товара, из них с установленной группой — 100%" in sample
    warn = juice.index('class="sample-alert"')
    assert warn < juice.index('<div class="kpis">') and "часть магазинов не дочитана" in juice[warn:]
    assert "10 товаров против 20 в прошлом полном обходе (−50%)" in juice[warn:juice.index('<div class="kpis">')]
    water = html(settings.site.out_dir, "/category/water/")
    assert "итогов обхода ещё нет" in block(water, "<h2>Выборка") and 'class="sample-alert"' not in water


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_data_page_shows_dataset_passport(export_dir, settings, monkeypatch, capsys):
    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    manifest = json.loads((out / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == json.loads((export_dir / "dataset" / "manifest.json").read_text(encoding="utf-8"))
    page = html(out, "/data/")
    edges = next(f for f in manifest["files"] if f["name"] == "edges.csv")
    assert f"<code>{edges['sha256']}</code>" in page and '<a href="/data/manifest.json">' in page
    assert f"Версия схемы — {export.DATASET_SCHEMA}" in page and "данные на 08.10.2026" in page
    assert "import csv" in page and "csv.DictReader" in page and "hashlib.sha256" in page
    assert "новая колонка в конце файла" in page and "удаление или переименование колонки" in page
    assert "Производитель — не владелец" in page and "поровну" in page
    # Публичный пример должен читать настоящие файлы выгрузки, включая числовую версию схемы и хеши.
    example = unescape(re.search(r"<pre><code>(.*?)</code></pre>", page, re.S).group(1))
    monkeypatch.chdir(out / "data")
    exec(compile(example, "data-page-example.py", "exec"), {})
    assert "Добрый" in capsys.readouterr().out


def test_site_refuses_export_with_broken_reference(export_dir, settings):
    """Проверка до записи: ребро на юрлицо, которого нет в выгрузке, — шаг site падает, прежний сайт остаётся."""
    path = export_dir / "edges.json"
    edges = json.loads(path.read_text(encoding="utf-8"))
    edges[0]["object"] = "org:ru:0000000000"
    path.write_text(json.dumps(edges, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(export.ExportError, match="неизвестный объект org:ru:0000000000"):
        build.build(export_dir, settings.site)
    assert not settings.site.out_dir.exists()


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_static_addresses_carry_content_version(export_dir, settings, tmp_path):
    """Стили и скрипты кешируются на сутки: адрес меняется вместе с содержимым — старый кеш после выкладки не берётся."""
    import shutil

    build.build(export_dir, settings.site)
    out = settings.site.out_dir
    home = html(out, "/")
    version = re.search(r'href="/static/site\.css\?v=([0-9a-f]{10})"', home).group(1)
    assert version == build.assets_version(build.HERE / "static")
    assert f'<html lang="ru" data-assets="{version}">' in home  # card.js и graph.js догружают скрипты с той же версией
    for path, script in (("/", "search.js"), ("/brand/dobryy/", "card.js"), ("/explore/", "explore.js"),
                         ("/compare/", "compare.js")):
        assert f'src="/static/{script}?v={version}"' in html(out, path), script
    shutil.copytree(build.HERE / "static", tmp_path / "static")
    (tmp_path / "static" / "site.css").write_text("body { color: red; }", encoding="utf-8")
    assert build.assets_version(tmp_path / "static") != version


def test_merged_sources_say_how_many_more(export_dir, settings):
    """Под звеном одна ссылка на «Магнит» за день и число остальных таких же: источников больше, чем видно."""
    d = Data.load(export_dir)
    ctx = pages.brand_page(d, d.brands["dobryy"], settings.site.base_url)
    ctx["chains"][0]["steps"][0]["sources"] = [{"publisher": "Магнит", "date": "01.10.2026", "url": "https://magnit.ru/x",
                                                "archived": False, "more": 11}]
    build._Writer(d, settings.site, settings.site.out_dir).page("brand.html", ctx)
    assert "Магнит, 01.10.2026</a> и ещё 11" in html(settings.site.out_dir, "/brand/dobryy/")


def test_niche_row_links_to_brands_that_did_not_fit(export_dir, settings):
    """Под владельцем — шесть марок и ссылка «ещё N» в режим изучения: строка не обрезается многоточием."""
    d = Data.load(export_dir)
    for i in range(8):
        d.brands[f"x{i}"] = {**d.brands["rich"], "id": f"x{i}", "name": f"Марка {i}", "shelf": {"juice": 1}}
    ctx = pages.category_page(d, "juice", settings.site.base_url)
    build._Writer(d, settings.site, settings.site.out_dir).page("category.html", ctx)
    page = html(settings.site.out_dir, "/category/juice/")
    assert 'и <a href="/explore/#cat=juice&amp;owner=ch-che-000-000-001&amp;shelf=fresh">ещё 4</a>' in page
    assert "Марка 3" in page and "Марка 4" not in page


@pytest.mark.integration  # 1,4–2,1 с (2026-10-25): запуск Python, импорт и компиляция шаблонов во втором процессе — ~0,6 с
def test_build_is_the_same_in_another_process(export_dir, settings, tmp_path):
    """Порядок обхода множеств зависит от PYTHONHASHSEED: сборка в другом процессе с другим зерном даёт те же байты."""
    import os
    import subprocess
    import sys

    build.build(export_dir, settings.site, tmp_path / "a")
    code = ("import sys; from pathlib import Path; from brands import config; from brands.site import build; "
            "build.build(Path(sys.argv[1]), config.load().site, Path(sys.argv[2]))")
    seed = "1" if os.environ.get("PYTHONHASHSEED") != "1" else "2"
    subprocess.run([sys.executable, "-c", code, str(export_dir), str(tmp_path / "b")], check=True, timeout=20,
                   env={**os.environ, "PYTHONHASHSEED": seed})
    a = {p.relative_to(tmp_path / "a"): p.read_bytes() for p in (tmp_path / "a").rglob("*") if p.is_file()}
    b = {p.relative_to(tmp_path / "b"): p.read_bytes() for p in (tmp_path / "b").rglob("*") if p.is_file()}
    assert a and [k for k in a if a[k] != b.get(k)] == [] and a.keys() == b.keys()


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_owner_map_page(export_dir, settings):
    counts = build.build(export_dir, settings.site)
    out = settings.site.out_dir
    page = html(out, "/map/")
    assert "<h1>Карта владельцев</h1>" in page and '<svg class="tree map"' in page
    assert "4 владельца и 6 брендов в справочнике, на полке — 6 брендов; у 1 бренда владелец не установлен." in page
    assert '<p class="map-tools" hidden>' in page  # кнопки масштаба показывает map.js
    assert re.search(r'<script src="/static/map\.js\?v=\w+" defer></script>', page.split("</main>", 1)[1])
    assert "а не доля продаж" in page and 'href="/group/ch-che-000-000-001/"' in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)</script>" not in page
    assert '<a href="/map/">Карта</a>' in html(out, "/") and '<a href="/map/" aria-current="page">Карта</a>' in page
    assert (out / "static" / "map.js").is_file() and counts["map_kb"] >= 1 and counts["map_missing"] == 0


def test_owner_map_page_has_search_index_and_group_list(site_out):
    out = site_out
    page = html(out, "/map/")
    assert '<div class="map-find" hidden>' in page  # поиск по карте показывает map.js
    assert 'id="map-q"' in page and 'role="combobox"' in page and 'aria-controls="map-q-results"' in page
    assert "map-index" not in page and '<p id="map-q-status" class="sr" aria-live="polite"></p>' in page
    # индекс — отдельный файл: map.js догружает его при первом фокусе в поле или по адресу #b=
    raw = (out / "map" / "index.json").read_text(encoding="utf-8")
    index = json.loads(raw)
    assert {e["k"] for e in index if e["t"] == "g"} >= {"ch-che-000-000-001"} and len(index) == 4 + 6
    assert raw == build._json(index) and "Добрый" in raw  # формат других JSON сайта: кириллица как есть
    # список групп — серверный HTML: без скрипта ведёт к участку карты (#g=…) и на страницу группы
    groups = page.split('<details class="map-groups">', 1)[1].split("</details>", 1)[0]
    assert '<a href="#g=ch-che-000-000-001">' in groups and '<a href="/group/ch-che-000-000-001/">' in groups
    assert "<summary>Группы списком — 4</summary>" in groups
    assert "<script>alert(1)</script>" not in page


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_namesake_page_names_the_section_and_links_the_other(con, settings):
    build.build(namesake_export(con, settings), settings.site)
    page = html(settings.site.out_dir, "/brand/dobryy/")
    assert "<h1>Кому принадлежит «Добрый (напитки)»</h1>" in page
    assert '<a href="/brand/pustoy/">Добрый (молочные продукты)</a>' in page
    assert "Под тем же названием" not in html(settings.site.out_dir, "/brand/rich/")


MAIN_NAV = [("/explore/", "Бренды"), ("/companies/", "Компании"), ("/shelf/", "Полка"), ("/map/", "Карта"),
            ("/compare/", "Сравнить")]
ABOUT_NAV = [("/methodology/", "Методология"), ("/data/", "Открытые данные"), ("/changes/", "Изменения"),
             ("/about/", "О проекте")]
NAV_LINK_RE = re.compile(r'<a href="([^"]+)"(?: aria-current="(?:page|location)")?>([^<]+)</a>')


def header(page: str) -> str:
    return page.split('<header class="top', 1)[1].split("</header>", 1)[0]


def test_header_menu_is_the_same_on_every_page(site_out):
    """Шапка: пять разделов, «О проекте» списком, «Штрихкод» у поиска и «Меню» для телефона — на каждой странице."""
    out = site_out
    for file in out.rglob("*.html"):
        head = header(file.read_text(encoding="utf-8"))
        nav = head.split('<nav class="nav"', 1)[1].split("</nav>", 1)[0]
        main, about = nav.split('<details class="nav-more', 1)
        assert NAV_LINK_RE.findall(main) == MAIN_NAV, file
        assert "<summary>О проекте</summary>" in about and NAV_LINK_RE.findall(about) == ABOUT_NAV, file
        assert re.search(r'<a class="btn scan-link" href="/scan/"(?: aria-current="page")?>Штрихкод</a>', head), file
        menu = head.split('<details class="menu"', 1)[1].split("</nav>", 1)[0]
        assert '<summary class="btn">Меню</summary>' in menu
        assert NAV_LINK_RE.findall(menu) == [("/explore/", "Бренды"), ("/scan/", "Сканировать штрихкод"),
                                             ("/compare/", "Сравнить марки"), ("/companies/", "Компании"),
                                             ("/shelf/", "Доли полки"), ("/map/", "Карта владельцев")] + ABOUT_NAV, file


def test_header_marks_current_section(site_out):
    out = site_out
    for path, current in (("/explore/", "/explore/"), ("/companies/", "/companies/"), ("/shelf/", "/shelf/"),
                          ("/map/", "/map/"), ("/compare/", "/compare/"), ("/scan/", "/scan/"),
                          ("/category/juice/", "/shelf/"), ("/group/ch-che-000-000-001/", "/companies/"),
                          ("/methodology/", "/methodology/"), ("/about/", "/about/")):
        head = header(html(out, path))
        # в широкой шапке и в меню телефона отметка одна и та же
        marker = "page" if path == current else "location"
        assert re.findall(rf'<a (?:class="[^"]+" )?href="([^"]+)" aria-current="{marker}"', head) == [current] * 2, path
    assert "aria-current" not in header(html(out, "/"))
    assert '<details class="nav-more is-current">' in header(html(out, "/data/"))
    assert '<details class="nav-more">' in header(html(out, "/shelf/"))


@pytest.mark.integration  # Полная сборка сайта / сквозной конвейер: под нагрузкой >1 с
def test_shelf_page_lists_niches_and_matrix(export_dir, settings):
    site = site_with(settings, public=True)
    build.build(export_dir, site)
    out = site.out_dir
    page = html(out, "/shelf/")
    assert "<title>Полка: ниши и кто где преобладает — Кто владеет</title>" in page
    assert "noindex" not in page and "<loc>https://ktovladeet.ru/shelf/</loc>" in (out / "sitemap.xml").read_text(
        encoding="utf-8")
    catalog = block(page, "<h2>Разделы и ниши")
    niches = re.findall(r'href="(/category/[^"]+)"', catalog)
    assert {"/category/drinks/", "/category/juice/", "/category/water/"} <= set(niches)
    assert all((out / n.lstrip("/") / "index.html").is_file() for n in niches)
    assert "Соки, нектары, морсы" in catalog and "4 товара" in catalog
    matrix = block(page, "<h2>Кто где преобладает")
    assert 'class="matrix"' in matrix and "а не доля продаж" in matrix and 'href="/methodology/#shelf"' in page


def test_home_first_screen_is_search_and_three_actions(site_out):
    out = site_out
    home = html(out, "/")
    hero = home.split('<section class="hero">', 1)[1].split("</section>", 1)[0]
    assert '<input id="q"' in hero
    actions = re.findall(r'<a class="btn[^"]*" href="([^"]+)"[^>]*>([^<]+)</a>', hero)
    assert actions == [("#q", "Найти по названию"), ("/scan/", "Ввести штрихкод"), ("/compare/", "Сравнить две марки")]
    assert re.search(r"Полка — каталог «Магнита»( в \d+ магазин\w+)?, данные на \d\d\.\d\d\.\d{4}\.", hero)
    assert 'href="/methodology/#shelf"' in hero
    assert 'class="kpis"' not in hero and '<ul class="stats-line">' in hero and "брендов на полке" in hero
    main = home.split("<main>", 1)[1].split("</main>", 1)[0]
    assert "<script" not in main  # переходы первого экрана — обычные ссылки
    assert main.index('id="niches"') < main.index('id="matrix"') < main.index('id="owners"')
    overview = block(home, "<h2>Кто где преобладает")
    assert '<details class="overview" open>' in overview and 'href="/shelf/">Вся полка' in overview


def test_home_overview_opens_only_first_section(export_dir, settings):
    d = Data.load(export_dir)
    ctx = pages.home_page(d, settings.site.base_url)
    ctx["sections"] = ctx["sections"] * 3
    build._Writer(d, settings.site, settings.site.out_dir).page("home.html", ctx)
    home = html(settings.site.out_dir, "/")
    assert home.count('<details class="overview" open>') == 1 and home.count('<details class="overview">') == 2


def _render(d, settings, out, template, ctx):
    build._Writer(d, settings.site, out).page(template, ctx)
    return html(out, ctx["path"])


def test_brand_card_order_answer_basis_date_bound_actions_then_suggestions(export_dir, settings, tmp_path):
    """Карточка: результат → основание → дата → граница знания → действия; доказательства (цепочка) — раньше подборок
    и в разметке, и на телефоне, где колонки идут друг под другом."""
    d = Data.load(export_dir)
    page = _render(d, settings, tmp_path, "brand.html", pages.brand_page(d, d.brands["dobryy"], settings.site.base_url))
    body = page.split("<main>", 1)[1]
    marks = ["Группа правообладателя знака", "<dt>Основание</dt>", "<dt>Дата</dt>", "<dt>Граница знания</dt>",
             "Что здесь означает «владелец»", 'class="card-actions"', 'id="evidence"', "Ещё у владельца",
             "Владельцы в нише"]
    at = [body.index(m) for m in marks]
    assert at == sorted(at), dict(zip(marks, at))
    assert '<a class="btn" href="/compare/#a=dobryy">Сравнить</a>' in body
    assert '<a class="btn" href="/group/ch-che-000-000-001/">Coca-Cola HBC AG · 2 бренда</a>' in body
    assert '<a class="btn" href="#evidence">Источники</a>' in body
    assert '<summary class="link">Ошибка в этом звене?</summary>' in body
    assert '<details class="explain">' in body  # объяснение раскрывается без JS


def test_share_actions_carry_the_text_built_at_build_time(export_dir, settings, tmp_path):
    """«Скопировать справку»: текст собран при сборке и лежит в разметке; кнопки рисует share.js, без JS их нет."""
    d = Data.load(export_dir)
    page = _render(d, settings, tmp_path, "brand.html", pages.brand_page(d, d.brands["dobryy"], settings.site.base_url))
    assert re.search(r'<div class="share-actions" data-share-url="https://ktovladeet\.ru/brand/dobryy/" '
                     r'data-share-title="[^"]+" data-share-text="«Добрый»: группа правообладателя знака[^"]+" data-share-menu hidden></div>', page)
    assert "\n" in re.search(r'data-share-text="([^"]+)"', page).group(1)  # строки справки — переводами строк
    assert '<script src="/static/share.js?v=' in page.split("</main>", 1)[1]
    group = _render(d, settings, tmp_path, "group.html", pages.group_page(d, AG, settings.site.base_url))
    assert 'class="share-actions"' in group and '<script src="/static/share.js?v=' in group
    water = _render(d, settings, tmp_path, "category.html", pages.category_page(d, "water", settings.site.base_url))
    assert 'data-share-text="Вода: ПАО «Магнит» — 50%;' in water
    d.brands["dobryy"]["name"] = 'Злой"><script>'
    d.memo.clear()
    evil = _render(d, settings, tmp_path, "brand.html", pages.brand_page(d, d.brands["dobryy"], settings.site.base_url))
    assert '"><script>' not in evil and "&#34;&gt;&lt;script&gt;" in evil


def test_section_short_ranking_comes_before_the_matrix(export_dir, settings, tmp_path):
    d = Data.load(export_dir)
    page = _render(d, settings, tmp_path, "category.html", pages.category_page(d, "drinks", settings.site.base_url))
    body = page.split("<main>", 1)[1]
    assert body.index('class="short"') < body.index('class="matrix-wrap"') < body.index("<h2>Доли полки</h2>")
    assert "Владелец не установлен" in body.split('class="short"', 1)[1].split('class="matrix-wrap"', 1)[0]
    assert "от 10 товаров в каталоге «Магнита»" in body  # знаменатель виден рядом с долями
    assert 'class="matrix-hint"' in body  # подсказка прокрутки
    assert '<td class="zero"><span aria-hidden="true">·</span><span class="sr">0%</span></td>' in body
    assert '<nav class="subnav" aria-label="Ниши раздела">' in body and 'href="/category/juice/"' in body
    assert '<p class="crumbs"><a href="/shelf/">Ниши</a> / ' in body  # крошка ведёт на страницу полки


def test_conditional_split_is_explained_on_brand_and_niche(export_dir, settings, tmp_path):
    """Марка двух групп: у её долей — «поровну, условно» и откуда группы; у ниши — вид «без условного деления»
    в <details>, со своим знаменателем."""
    d = Data.load(export_dir)
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    d.brands["rich"]["chains"].append({**d.brands["moya-tsena"]["chains"][0]})
    card = _render(d, settings, tmp_path, "brand.html", pages.brand_page(d, d.brands["rich"], settings.site.base_url))
    assert "Товары марки поделены между 2 группами поровну, условно: у каждой — по 0,5 товара." in card
    juice = _render(d, settings, tmp_path, "category.html", pages.category_page(d, "juice", settings.site.base_url))
    assert "из них 0,5 — условно" in juice and '<details class="single">' in juice
    assert "Другой знаменатель — 3 товара: не входят 1 товар марок с несколькими группами." in juice


def test_other_groups_block_is_neutral_and_links_compare(export_dir, settings, tmp_path):
    d = Data.load(export_dir)
    d.brands["x"] = {**d.brands["moya-tsena"], "id": "x", "name": "Икс", "shelf": {"juice": 2}, "categories": ["juice"]}
    d.brands["u"] = {**d.brands["pustoy"], "id": "u", "name": "Ничья", "shelf": {"juice": 1}, "categories": ["juice"]}
    page = _render(d, settings, tmp_path, "brand.html", pages.brand_page(d, d.brands["dobryy"], settings.site.base_url))
    block = page.split("<h3>Другие группы в нише", 1)[1].split("</section>", 1)[0]
    assert 'href="/compare/#a=dobryy&amp;b=x"' in block and "ПАО «Магнит»" in block
    assert "не рекомендация" in block and "независимы" not in block
    assert "Недостаточно данных" in block and 'href="/explore/#cat=juice&amp;shelf=unknown"' in block


@pytest.mark.integration
def test_history_and_feeds_keep_names_and_basis_after_three_label_changes(con, settings):
    from test_resolve import shelf_label

    makers = [("Фабрика альфа", "3400000011"), ("Фабрика бета", "3400000029"), ("Фабрика гамма", "3400000037")]
    for name, inn in makers:
        clock.set_now(clock.now() + dt.timedelta(days=1))
        shelf_label(con, "1", name, inn)
        resolve.run(con, settings, accept_held=True)
    export.run(con, settings)
    build.build(settings.export_dir, settings.site)
    out = settings.site.out_dir
    for path in ("brand/dobryy/index.html", "brand/dobryy/rss.xml", "changes/rss.xml", "changes/index.html"):
        body = (out / path).read_text(encoding="utf-8")
        visible = re.sub(r"<guid.*?</guid>", "", body)
        assert "Сведений о переходе прав нет" in visible and "ru:3400000011" not in visible
        assert "Фабрика альфа" in body and "Фабрика бета" in body


def test_retailer_cards_have_distinct_link_text_and_dates(con, settings):
    from test_resolve import shelf_label

    for i in range(1, 4):
        shelf_label(con, str(i), "Фабрика", "3400000011")
    resolve.run(con, settings)
    clock.set_now(clock.now() + dt.timedelta(days=settings.stale_days + 1))
    export.run(con, settings)
    data = Data.load(settings.export_dir)
    ctx = pages.brand_page(data, data.brands["dobryy"], settings.site.base_url)
    build._Writer(data, settings.site, settings.site.out_dir).page("brand.html", ctx)
    body = html(settings.site.out_dir, "/brand/dobryy/")
    assert "по этикетке" in body and "Проверено 08.10.2026 · устарело" in body
    for i in range(1, 4):
        assert f"товар {i}" in body
