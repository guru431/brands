"""Сборка сайта: выгрузка → страницы, поиск, служебные файлы. Одна и та же выгрузка даёт одинаковые байты."""
from __future__ import annotations

import datetime as dt
import email.utils
import functools
import hashlib
import json
import shutil
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from brands import export
from brands.config import SiteSettings
from brands.fsutil import staging
from brands.site import explore, market, pages, scan
from brands.site.data import Data
from brands.site.search import search_index
from brands.site.text import heat_legend, plural, ru_date

HERE = Path(__file__).parent
STATIC_PAGES = (
    ("/methodology/", "methodology.html", "Методология",
     "Как мы проверяем владельцев марок, определяем контроль и считаем долю товаров в каталоге «Магнита»."),
    ("/data/", "data.html", "Открытые данные",
     "Скачайте данные о марках и владельцах в CSV, проверьте источники и полноту каталога «Магнита»."),
    ("/about/", "about.html", "О проекте",
     "Кто ведёт некоммерческий справочник владельцев брендов и как сообщить об ошибке в цепочке."),
)
RSS_ITEMS = 100


def assets_version(static: Path) -> str:
    """Версия статики — хеш всех её файлов. Стоит в адресах стилей и скриптов: браузер кеширует их на сутки
    (templates/htaccess), а с новым адресом после выкладки берёт новый файл."""
    digest = hashlib.sha256()
    for path in sorted(p for p in static.rglob("*") if p.is_file()):
        digest.update(path.relative_to(static).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


@functools.cache
def _templates() -> Environment:
    """Одно окружение на процесс: шаблоны компилируются один раз, а не на каждую сборку (тесты собирают сайт сотни
    раз, компиляция была половиной времени сборки). Изменённый файл шаблона Jinja перечитывает сама (auto_reload)."""
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=True, trim_blocks=True,
                      lstrip_blocks=True, keep_trailing_newline=True, undefined=StrictUndefined)
    env.globals["heat_legend"] = heat_legend()  # шкала матрицы — из порогов text.HEAT, а не из текста шаблона
    env.globals["plural"] = plural
    return env


def _env() -> Environment:
    env = _templates()
    env.globals["assets"] = assets_version(HERE / "static")  # на каждую сборку: статика могла смениться
    return env


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _rfc822(iso_date: str) -> str:
    return email.utils.format_datetime(dt.datetime.fromisoformat(iso_date).replace(tzinfo=dt.timezone.utc),
                                       usegmt=True)


class _Writer:
    def __init__(self, d: Data, site: SiteSettings, out: Path):
        self.d, self.site, self.out, self.env = d, site, out, _env()
        self.sitemap: list[tuple[str, str]] = []
        self.pages = 0
        self.common = {"site": site, "base": site.base_url, "attribution": d.meta["attribution"],
                       "data_date": ru_date(d.built), "description": "", "jsonld": [],
                       "has_shelf": bool(market.market(d).total),  # без товаров нет ни матрицы, ни плиток ниш
                       "stale_days": plural(d.meta["stale_days"], ("дня", "дней", "дней")),
                       "shelf_days": plural(d.meta["shelf_fresh_days"], ("день", "дня", "дней"))}

    def file(self, path: str, content: str) -> None:
        rel = path.lstrip("/")
        target = self.out / (rel + "index.html" if path.endswith("/") else rel)
        if not target.resolve().is_relative_to(self.out.resolve()):
            raise ValueError("путь вне каталога сайта")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")

    def page(self, template: str, ctx: dict) -> None:
        indexable = self.site.public and ctx["indexable"]
        robots = "noindex, nofollow" if not self.site.public else (None if indexable else "noindex, follow")
        html = self.env.get_template(template).render(**{**self.common, **ctx}, robots=robots,
                                                      canonical=self.site.base_url + ctx["path"])
        self.file(ctx["path"], html)
        self.pages += 1
        if indexable:
            self.sitemap.append((ctx["path"], ctx["lastmod"]))

    def text(self, template: str, path: str, **ctx) -> None:
        self.file(path, self.env.get_template(template).render(**self.common, **ctx))


def build(export_dir: Path, site: SiteSettings, out_dir: Path | None = None) -> dict[str, int]:
    if not site.public and not site.htpasswd_path:
        raise ValueError("[site] htpasswd_path пуст при public = false: закрыть сайт паролем нечем")
    d = Data.load(export_dir)
    export.verify(export_dir)  # до записи: выгрузка с битой ссылкой не становится сайтом и не уходит в publish
    out = out_dir or site.out_dir
    with staging(out) as tmp:
        shutil.copytree(HERE / "static", tmp / "static")
        shutil.copytree(export_dir / "dataset", tmp / "data")
        d.memo["dataset_id"] = json.loads((tmp / "data" / export.MANIFEST).read_text(encoding="utf-8"))["dataset_id"]
        w = _Writer(d, site, tmp)

        w.page("home.html", pages.home_page(d, site.base_url))
        w.page("companies.html", pages.companies_page(d, site.base_url))
        w.page("shelf.html", pages.shelf_page(d, site.base_url))
        owner_map = pages.map_page(d, site.base_url)
        w.page("map.html", owner_map)
        w.file("/map/index.json", _json(owner_map["index"]))  # поиск по карте: map.js догружает при первом фокусе в поле
        w.page("scan.html", pages.scan_page(d, site.base_url))
        w.file("/scan/brands.json", _json(scan.scan_index(d)))
        w.file("/scan/hit.txt", "")  # счётчик сканера: scan.js запрашивает файл с исходом в адресе — считает журнал Apache
        for brand in d.brands.values():
            page = pages.brand_page(d, brand, site.base_url)
            w.page("brand.html", page)
            items = []
            for change in reversed(pages.owner_history(brand)):
                item = pages.describe_change(d, change)
                items.append({"text": item["text"], "url": page["path"], "pub_date": _rfc822(change["date"]),
                              "guid": f"brand:{brand['id']}:{change['build']}"})
            w.text("rss.xml", f"{page['path']}rss.xml", items=items, feed_name=brand["name"], feed_path=page["path"])
            w.file(f"/brand/{brand['id']}/graph.json", _json(explore.brand_graph(d, brand)))
        w.page("explore.html", explore.explore_page(d))
        w.page("compare.html", explore.compare_page(d))
        explore_json = _json(explore.explore_data(d))
        w.file("/explore/data.json", explore_json)
        for org in d.orgs.values():
            w.page("company.html", pages.company_page(d, org, site.base_url))
        for ref in d.groups:
            if ref in d.orgs:
                w.page("group.html", pages.group_page(d, ref, site.base_url))
        for category_id in d.categories:
            w.page("category.html", pages.category_page(d, category_id, site.base_url))
        changes = pages.changes_page(d, site.base_url)
        w.page("changes.html", changes)
        items = [item for day in changes["days"] for item in day["items"]][:RSS_ITEMS]
        w.text("rss.xml", "/changes/rss.xml", items=[{**i, "pub_date": _rfc822(i["iso"])} for i in items])
        dataset = pages.data_view(json.loads((export_dir / "dataset" / export.MANIFEST).read_text(encoding="utf-8")))
        for path, template, title, description in STATIC_PAGES:
            w.page(template, {"path": path, "title": title, "jsonld": [], "indexable": True, "lastmod": d.built,
                              "dataset": dataset, "description": description})
        w.text("404.html", "/404.html", title="Страница не найдена", robots="noindex, nofollow",
               canonical=site.base_url + "/404.html")
        w.page("report-thanks.html", {"path": "/report/thanks/", "title": "Спасибо за сообщение", "jsonld": [],
                                      "indexable": False, "lastmod": d.built})
        w.file("/report/ids.txt", f"build={d.report_build}\n" + "".join(f"{i}\n" for i in d.edge_ids()))
        shutil.copy(HERE / "php" / "report.php", tmp / "report.php")

        w.text("robots.txt", "/robots.txt")
        w.text("htaccess", "/.htaccess")
        w.text("sitemap.xml", "/sitemap.xml", urls=sorted(w.sitemap))
        w.file("/search.json", _json(search_index(d)))

        from brands.site.publish import write_manifest

        write_manifest(tmp, site, d.report_build)
    return {"pages": w.pages, "brands": len(d.brands), "indexable": len(w.sitemap), "public": int(site.public),
            "explore_kb": round(len(explore_json.encode("utf-8")) / 1024),
            "map_kb": round(len(owner_map["map"].encode("utf-8")) / 1024), "map_missing": owner_map["missing"]}
