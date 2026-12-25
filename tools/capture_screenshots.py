"""Reproduce the README gallery from the real site builder and a fictional catalogue."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
import datetime as dt
from functools import partial
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from brands import clock, config, db, export, resolve, store
from brands.site import build

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from sitedata import add, shelf

ORIGIN = "https://brands.test"
CODE = "96385074"
# Group, manufacturer, then (brand, category, number of catalogue items).
CATALOGUE = [
    ("Северная долина", "Сады Приозёрья", [("Летосад", "juice", 22), ("Иней", "water", 11),
                                          ("Чайный склон", "tea-kvass", 16)]),
    ("Северная долина", "Луговые соки", [("Ябломир", "juice", 13), ("Лимонная бухта", "soda", 18),
                                         ("Северный ритм", "energy-beer", 6)]),
    ("Тихий берег", "Береговые воды", [("Брусничный лес", "juice", 23), ("Лесной ключ", "water", 28),
                                        ("Клюква и лёд", "soda", 8), ("Хлебная роща", "tea-kvass", 9)]),
    ("Восток Групп", "Дальние сады", [("Мандариновый дом", "juice", 17), ("Девять рек", "water", 6),
                                       ("Таёжная мята", "tea-kvass", 24), ("Voltra", "energy-beer", 21)]),
    ("Орбита вкуса", "Завод напитков Орбита", [("Вишнёвый круг", "juice", 11), ("Лунада", "soda", 32),
                                               ("Пульсар", "energy-beer", 13)]),
    ("Медовый край", "Южный урожай", [("Абрикосовый двор", "juice", 9), ("Родниковый лог", "water", 14),
                                       ("Медовый квас", "tea-kvass", 7), ("Лайм и мёд", "soda", 4)]),
]


def build_demo(temp: Path, output: Path) -> None:
    clock.set_now(dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc))
    settings = replace(config.load(config.DEFAULT_CONFIG), db_path=temp / "demo.sqlite",
                       export_dir=temp / "export", owner_pages_path=temp / "owner-pages.toml")
    site = replace(settings.site, base_url=ORIGIN, out_dir=output, contact_email="", public=True,
                   htpasswd_path="", publish_target="", reports_source="")
    with closing(db.connect(settings.db_path)) as con:
        db.seed(con, settings)
        orgs = {}
        for group, maker, brands in CATALOGUE:
            for name in (group, maker):
                if name in orgs:
                    continue
                inn = f"{len(orgs) + 1:010d}"
                orgs[name] = store.upsert_org(con, store.Org(f"ru:{inn}", name, "ru", country="RU", inn=inn))
                if name == group:
                    add(con, "org:" + orgs[group], "chain_end", "end:public_company", "registry", "egrul", inn)
            add(con, "org:" + orgs[maker], "owner", "org:" + orgs[group], "registry", "egrul", orgs[maker],
                share_exact=100.0)
            for name, category, count in brands:
                slug = store.upsert_brand(con, name, category)
                add(con, "brand:" + slug, "sold_in", "retailer:magnit", "retailer", "magnit.ru", slug)
                add(con, "brand:" + slug, "manufacturer", "org:" + orgs[maker], "retailer", "magnit.ru", slug)
                shelf(con, slug, category, count, orgs[maker])
        # Five items with no known owner still count towards the 100 items in juice.
        unknown = store.upsert_brand(con, "Пять яблок", "juice")
        add(con, "brand:" + unknown, "sold_in", "retailer:magnit", "retailer", "magnit.ru", unknown)
        shelf(con, unknown, "juice", 5)
        if resolve.run(con, settings).status != "ok":
            raise RuntimeError("Demo build was not accepted")
        export.run(con, settings)
    build.build(settings.export_dir, site)


COMPARISON = ("/compare/#a=letosad&b=yablomir", ".compare-col:nth-child(2) .common")
JUICE = ("/category/juice/", ".rowline")
SCALE = 2
SCREENS = [
    ("compare-graph", *COMPARISON),
    ("home", "/", ".niches"),
    ("brand", "/brand/letosad/", ".chain"),
    ("compare", *COMPARISON),
    ("graph", "/explore/#view=graph&owner=0000000001", ".graph-canvas canvas"),
    ("map", "/map/", ".map-view svg"),
    ("group", "/group/0000000001/", ".byniche"),
    ("category", *JUICE),
    ("matrix", "/shelf/#matrix", "#matrix table"),
    ("explore", "/explore/#view=table&cat=juice", "#explore-app tbody tr"),
    ("data", "/data/", ".dataset-files tbody tr"),
    ("scan-mobile", "/scan/", "[data-result] h2"),
    ("brand-mobile", "/brand/letosad/", ".answer-box"),
    ("category-mobile", *JUICE),
]


def frame_section(page, selector: str) -> None:
    """Keep the start of the section visible below the sticky navigation."""
    page.locator(selector).first.evaluate("""el => {
        const header = document.querySelector('header.top').offsetHeight;
        window.scrollBy(0, el.getBoundingClientRect().top - header - 14);
    }""")


def check_mobile(browser, serve) -> None:
    errors = []
    page = browser.new_page(viewport={"width": 320, "height": 740}, has_touch=True, is_mobile=True,
                            locale="ru-RU", reduced_motion="reduce")
    page.route("**/*", partial(serve, errors))
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(10000)

    def dialog(selector, button):
        page.locator(button).first.click()
        layer = page.locator(selector)
        layer.wait_for()
        if selector == ".graph-layer":
            layer.locator("canvas").first.wait_for()
        for key in ("Tab", "Shift+Tab"):
            page.locator(".logo").focus()
            page.keyboard.press(key)
            if not layer.evaluate("el => el.contains(document.activeElement)"):
                raise RuntimeError(f"{key} left {selector}")
        page.keyboard.press("Escape")
        layer.wait_for(state="hidden")
        if page.locator(button).first.get_attribute("aria-expanded") != "false":
            raise RuntimeError(f"{button} still expanded")

    measured = set()
    for path in dict.fromkeys([s[1] for s in SCREENS] + ["/about/", "/methodology/"]):
        page.set_viewport_size({"width": 320, "height": 740})
        page.goto(ORIGIN + path)
        page.evaluate("document.fonts.ready")
        if path == "/":
            page.locator(".menu > summary").click()
            page.locator(".menu-about > summary").click()
            if not page.locator(".menu-about").evaluate("""el => {
                const boxes = Array.from(el.querySelectorAll('summary, a'), a => a.getBoundingClientRect());
                return boxes.length > 1 && boxes.every((r,i) => r.height >= 44 && (!i || r.top >= boxes[i-1].bottom));
            }"""):
                raise RuntimeError("Mobile menu targets overlap or are too small")
        elif path == "/brand/letosad/":
            dialog(".graph-layer", ".chain-actions button")
        elif path.startswith("/explore/"):
            dialog(".facets.open", ".facets-open")
        if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
            raise RuntimeError(f"Horizontal overflow at 320px on {path}")
        # Карточки на телефоне заменяют SVG списком. Измеряем плашки в видимом дереве.
        page.set_viewport_size({"width": 1280, "height": 900})
        page.evaluate("document.fonts.ready")
        for kind, fits in page.locator(".n-top, .n-hl").evaluate_all("""nodes => nodes.map(n => {
            const t = n.querySelector('text').getBBox(), r = n.querySelector('rect').getBBox();
            return [n.getAttribute('class'), t.width > 0 && t.x >= r.x && t.x+t.width <= r.x+r.width &&
                    t.y >= r.y && t.y+t.height <= r.y+r.height];
        })"""):
            if not fits:
                raise RuntimeError(f"{kind} text exceeds its pill on {path}")
            measured.add(kind)
    if errors or not {"n-hl", "n-top"} <= measured:
        raise RuntimeError(f"Browser errors {errors}, measured {measured}")
    page.close()


def capture(site: Path, output: Path, *, check=False) -> None:
    from playwright.sync_api import sync_playwright

    site = site.resolve()

    def serve(errors, route):
        url = urlsplit(route.request.url)
        if url.hostname == "world.openfoodfacts.org" and url.path == f"/api/v2/product/{CODE}.json":
            route.fulfill(json={"status": 1, "product": {"code": CODE, "brands": "Летосад",
                                                        "product_name": "Яблочный сок"}},
                          headers={"Access-Control-Allow-Origin": ORIGIN})
            return
        file = (site / url.path.lstrip("/")).resolve()
        if file.is_dir():
            file /= "index.html"
        if route.request.url.startswith(ORIGIN + "/") and file.is_relative_to(site) and file.is_file():
            route.fulfill(path=file)
        else:
            errors.append(route.request.url)
            route.abort()

    manifest = []
    if not check:
        output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        if check:
            check_mobile(browser, serve)
            browser.close()
            print("Mobile layout, menu, SVG and keyboard checks passed")
            return
        for name, url, ready in SCREENS:
            errors = []
            mobile = name.endswith("-mobile")
            if name == "compare-graph":
                width, height = 1280, 800
            else:
                width, height = (390, 844) if mobile else (1440, 1000)
            page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile,
                                    has_touch=mobile, device_scale_factor=SCALE, locale="ru-RU",
                                    reduced_motion="reduce")
            page.route("**/*", partial(serve, errors))
            page.on("pageerror", lambda exc, log=errors: log.append(str(exc)))
            page.set_default_timeout(8000)
            page.goto(ORIGIN + url)
            page.locator("button.theme").click()
            page.mouse.move(0, 0)
            if name == "scan-mobile":
                page.locator("[data-agree]").click()
                page.locator("input[name=code]").fill(CODE)
                page.locator(".scan-form button").click()
            page.locator(ready).first.wait_for()
            page.evaluate("document.fonts.ready")
            if name == "compare-graph":
                page.locator(".compare-graph button").click()
                page.mouse.move(0, 0)
                page.locator(".compare-graph .graph-canvas canvas").first.wait_for()
                frame_section(page, ".compare-cols")
            elif name == "category-mobile":
                frame_section(page, "section:has(.rowline)")
            layout_ok = page.evaluate("""() => document.documentElement.lang === 'ru'
                && document.documentElement.dataset.theme === 'dark'
                && document.documentElement.scrollWidth <= innerWidth""")
            if layout_ok and not errors:
                page.screenshot(path=output / f"{name}.png", animations="disabled")
            page.close()
            if errors or not layout_ok:
                raise RuntimeError(f"{name}: check browser errors or layout {errors}")
            manifest.append({"file": f"{name}.png", "path": url, "viewport": [width, height],
                             "device_scale_factor": SCALE, "theme": "dark", "language": "ru"})
        browser.close()
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check mobile layout and keyboard access without writing images")
    mode.add_argument("--demo", action="store_true", help="Build data/readme-demo only, without Playwright")
    mode.add_argument("--output", type=Path, default=ROOT / "docs" / "screenshots", help="Gallery directory")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        site = ROOT / "data" / "readme-demo" if args.demo else Path(temp) / "site"
        build_demo(Path(temp), site)
        if not args.demo:
            capture(site, args.output, check=args.check)


if __name__ == "__main__":
    main()
