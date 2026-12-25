"""Карта владельцев: деревья всех групп на одном листе и поле брендов без владельца. Раскладка и SVG — при сборке
(спецификация 2026-10-13-brands-owner-map-design); там же индекс поиска по карте и список групп."""
from __future__ import annotations

from markupsafe import Markup, escape

from brands.site import market, text, tree
from brands.site.data import Data

PAD, GAP_X, GAP_Y = 24, 40, 28          # поля листа; зазоры между деревьями
MIN_WIDTH, RATIO, STEP = 1100, 1.5, 50  # лист не уже; пропорция, к которой подбирается ширина; точность подбора
HIT = 8                                 # подложка дерева шире его: подсветка группы при наведении
PILL_GAP, TITLE_H = 8, 44               # поле «без владельца»: зазор между плашками, высота заголовка
BRANDS = ("бренд", "бренда", "брендов")


def _items(d: Data, brand_id: str) -> int:
    return sum(d.brands[brand_id]["shelf"].values())


def _brand_urls(node: dict) -> set[str]:
    """Адреса марок, которые стоят в дереве."""
    if node["kind"] == "brand":
        return {node["url"]}
    return {url for child in node["children"] for url in _brand_urls(child)}


def group(d: Data, ref: str) -> dict | None:
    """Дерево группы для карты: схема группы; марки, до которых схема не дошла (звено цепочки пропало из выгрузки),
    стоят под владельцем напрямую — на карте есть каждая марка группы. Владелец ведёт на страницу группы; note — его
    доля всей полки. Марок нет — None."""
    root = tree.group_tree(d, ref) or {"name": d.name(ref), "kind": "top", "children": []}
    placed = _brand_urls(root)
    ids = sorted((b for b in d.groups.get(ref, {"brands": []})["brands"]
                  if b in d.brands and d.brand_url(b) not in placed),
                 key=lambda b: (-_items(d, b), d.brands[b]["name"].casefold(), b))
    root["children"] += [{"name": d.brands[b]["name"], "url": d.brand_url(b), "kind": "brand", "children": []}
                         for b in ids]
    if not root["children"]:
        return None
    own = market.owner_items(d, ref)
    return {**root, "url": d.group_url(ref),
            "note": text.share(market.pct(own, market.market(d).total)) if own else ""}


def pack(boxes: list[dict], width: int) -> float:
    """Расставляет прямоугольники (w, h) на листе шириной width: пишет им x, y, возвращает нижний край последнего
    ряда. Первый из оставшихся открывает ряд и задаёт его высоту; справа — колонки: колонку открывает первый, кто
    помещается по ширине, под ним встают следующие, пока хватает высоты ряда."""
    rest, y, bottom = list(boxes), PAD, PAD
    while rest:
        first, rest = rest[0], rest[1:]
        first["x"], first["y"] = PAD, y
        x, row_h = PAD + first["w"] + GAP_X, first["h"]
        while rest:
            column, cy = [], y
            for b in rest:
                if x + b["w"] <= width - PAD and cy + b["h"] <= y + row_h:
                    b["x"], b["y"] = x, cy
                    cy += b["h"] + GAP_Y
                    column.append(b)
            if not column:
                break
            taken = {id(b) for b in column}
            rest = [b for b in rest if id(b) not in taken]
            x += max(b["w"] for b in column) + GAP_X
        bottom = y + row_h
        y = bottom + GAP_Y
    return bottom


def _lost(d: Data) -> list[dict]:
    """Плашки брендов без владельца: по убыванию числа товаров, затем по названию."""
    brands = sorted((b for b in d.brands.values() if not b["tops"]),
                    key=lambda b: (-_items(d, b["id"]), b["name"].casefold(), b["id"]))
    pills = []
    for b in brands:
        label, width = tree.fit(b["name"])
        pills.append({"name": b["name"], "label": label, "w": width, "kind": "lost", "url": d.brand_url(b["id"])})
    return pills


def _wrap(pills: list[dict], width: int, top: float) -> float:
    """Расставляет плашки строками внутри поля, которое начинается на высоте top; возвращает нижний край поля."""
    left, right = 2 * PAD, width - 2 * PAD
    x, y = left, top + TITLE_H
    for p in pills:
        if x > left and x + p["w"] > right:
            x, y = left, y + tree.HEIGHT + PILL_GAP
        p["x"], p["y"] = x, y
        x += p["w"] + PILL_GAP
    return y + tree.HEIGHT + PAD


def sheet(d: Data) -> dict:
    """Лист карты: деревья групп с местами, плашки поля «без владельца», размеры. Та же выгрузка — тот же лист.
    missing — марки с владельцем, которых нет ни в одном дереве (владельца нет среди юрлиц выгрузки): на карте их
    нет, число идёт в итоги шага site."""
    trees, placed = [], set()
    for rank, ref in enumerate(market.all_owners(d)):
        root = group(d, ref)
        if root:
            placed |= _brand_urls(root)
            body, w, h = tree.draw(root)
            trees.append({"ref": ref, "root": root, "body": body, "w": w, "h": h, "rank": rank,
                          "slug": d.orgs[ref]["slug"]})  # all_owners — только владельцы из orgs
    trees.sort(key=lambda t: (-t["h"], t["rank"]))
    missing = sum(1 for b in d.brands.values() if b["tops"] and d.brand_url(b["id"]) not in placed)
    pills = _lost(d)

    def layout(width: int) -> tuple[float, float]:
        """Расставляет деревья и плашки на листе этой ширины; возвращает верх поля «без владельца» и высоту листа."""
        bottom = pack(trees, width)
        if not pills:
            return bottom, bottom + PAD
        top = bottom + GAP_Y if trees else PAD
        return top, _wrap(pills, width, top) + PAD

    low = max([MIN_WIDTH] + [t["w"] + 2 * PAD for t in trees])
    width = low
    field_top, height = layout(width)
    if trees and width / height < RATIO:
        high = max(low, sum(t["w"] + GAP_X for t in trees) + 2 * PAD)  # все деревья в один ряд
        while high - low > STEP:
            mid = (low + high) // 2
            if mid / layout(mid)[1] >= RATIO:
                high = mid
            else:
                low = mid
        width = high
        field_top, height = layout(width)
    return {"trees": trees, "lost": pills, "field_top": field_top, "width": width, "height": height,
            "shares": any(t["root"]["note"] for t in trees), "missing": missing}


def svg(sheet: dict) -> Markup:
    """Лист карты: дерево группы — <g class="grp"> с подложкой, поле «без владельца» — <g class="lost">.
    id дерева «g=<slug>» — адрес участка: ссылка #g=<slug> ведёт к нему и без скрипта.
    --w — натуральная ширина листа: на узком экране карта показывается в этом размере (site.css)."""
    parts = []
    for t in sheet["trees"]:
        parts.append(f'<g class="grp" id="g={escape(t["slug"])}" transform="translate({t["x"]:g} {t["y"]:g})">'
                     f'<rect class="hit" x="{-HIT}" y="{-HIT}" width="{t["w"] + 2 * HIT:g}" '
                     f'height="{t["h"] + 2 * HIT:g}" rx="10"/>{t["body"]}</g>')
    pills, width, height = sheet["lost"], sheet["width"], sheet["height"]
    if pills:
        top = sheet["field_top"]
        title = f"Владелец не установлен — {text.plural(len(pills), BRANDS)}"
        parts.append(f'<g class="lost"><rect class="field" x="{PAD}" y="{top:g}" width="{width - 2 * PAD:g}" '
                     f'height="{height - PAD - top:g}" rx="14"/>'
                     f'<text class="field-title" x="{2 * PAD}" y="{top + TITLE_H / 2:g}">{escape(title)}</text>'
                     f'{"".join(tree.pill(p) for p in pills)}</g>')
    return Markup(f'<svg class="tree map" aria-label="Карта владельцев" width="{width:g}" height="{height:g}" '
                  f'viewBox="0 0 {width:g} {height:g}" style="--w:{width:g}px">{"".join(parts)}</svg>')


def _brand_nodes(node: dict):
    if node["kind"] == "brand":
        yield node
    for child in node["children"]:
        yield from _brand_nodes(child)


def _brand_id(url: str) -> str:
    return url.removeprefix("/brand/").rstrip("/")  # обратное к Data.brand_url


def index(sheet: dict) -> list[dict]:
    """Индекс поиска по карте — файл /map/index.json (static/map.js): группы в порядке листа, затем марки по названию.
    t — g или b, k — slug группы или id бренда (адрес участка #g=<k>, #b=<k>), n — название, s — подпись строки,
    u — страница группы, g — дерево марки, x y w h — плашка марки на листе. Прямоугольник группы скрипт берёт из SVG
    (дерево с id «g=<slug>»): #g= работает и без индекса. Марка в нескольких деревьях — одна строка: ведёт к первому
    дереву, подпись называет всех владельцев."""
    groups, brands, owners, places = [], {}, {}, {}
    for t in sheet["trees"]:
        root = t["root"]
        groups.append({"t": "g", "k": t["slug"], "n": root["name"], "s": text.plural(len(_brand_urls(root)), BRANDS),
                       "u": root["url"]})
        for n in _brand_nodes(root):
            key = _brand_id(n["url"])
            brands.setdefault(key, {"t": "b", "k": key, "n": n["name"], "u": root["url"], "g": t["slug"],
                                    "x": t["x"] + n["x"], "y": t["y"] + n["y"], "w": n["w"], "h": tree.HEIGHT})
            if root["name"] not in owners.setdefault(key, []):
                owners[key].append(root["name"])
            if any(p["g"] == t["slug"] for p in places.get(key, ())):
                continue
            places.setdefault(key, []).append({"g": t["slug"], "name": root["name"], "u": root["url"],
                                               "x": t["x"] + n["x"], "y": t["y"] + n["y"],
                                               "w": n["w"], "h": tree.HEIGHT})
    for p in sheet["lost"]:
        key = _brand_id(p["url"])
        brands[key] = {"t": "b", "k": key, "n": p["name"], "u": None, "g": None,
                       "x": p["x"], "y": p["y"], "w": p["w"], "h": tree.HEIGHT}
    for key, entry in brands.items():
        entry["s"] = ", ".join(owners[key]) if key in owners else "владелец не установлен"
        if len(places.get(key, ())) > 1:
            entry["groups"] = places[key]
    return groups + sorted(brands.values(), key=lambda e: (e["n"].casefold(), e["k"]))


def group_rows(sheet: dict) -> list[dict]:
    """Список групп над картой — вход на узком экране и без скрипта, со ссылкой на участок карты. По числу марок, затем
    по названию: алфавит полного названия собрал бы группы по правовой форме («АО «…», «ООО «…»)."""
    rows = [{"name": t["root"]["name"], "slug": t["slug"], "url": t["root"]["url"], "n": len(_brand_urls(t["root"]))}
            for t in sheet["trees"]]
    rows.sort(key=lambda r: (-r["n"], r["name"].casefold(), r["slug"]))
    return [{**r, "brands": text.plural(r["n"], BRANDS)} for r in rows]
