"""Схема группы: верхний владелец → юрлица группы → бренды; SVG рисуется при сборке (спецификация сайта 3, 5.9)."""
from __future__ import annotations

from collections import defaultdict

from markupsafe import Markup, escape

from brands.site.data import Data

ROW, GAP, HEIGHT, MAX_LABEL, MAX_WIDTH = 36, 46, 28, 32, 270
NEAR = 6  # сколько соседних марок той же компании показывает схема на карточке бренда
# Запас ширины плашки владельца, сверх знака на знак подписи: жирное название — до 9,3 px на знак против оценки 7,6,
# а ширина текста SVG на карте меняется с масштабом на ±5%. Без запаса конец названия или доля выходит за тёмную
# плашку и там не виден (проверено в Edge на масштабах 0,3–2).
TOP_SLACK = 10


def _holds_highlight(node: dict) -> bool:
    return node["kind"] == "hl" or any(_holds_highlight(child) for child in node["children"])


def group_tree(d: Data, top: str, highlight: str | None = None) -> dict | None:
    """Дерево группы; юрлицо без брендов под ним не показывается. Нечего показать — None.
    С highlight (карточка бренда) — только путь от владельца до этой марки и NEAR соседних марок той же компании:
    вся группа из сотни брендов на каждой карточке — это SVG в тысячи пикселей."""
    if top not in d.orgs:
        return None
    starts: dict[str, list[str]] = defaultdict(list)  # юрлицо → бренды, цепочка которых начинается с него
    for brand_id in d.groups.get(top, {}).get("brands", []):
        for chain in d.brands.get(brand_id, {}).get("chains", []):
            if chain["top"] == top and brand_id not in starts[chain["start_ref"]]:
                starts[chain["start_ref"]].append(brand_id)

    def items(brand_id: str) -> int:
        return sum(d.brands[brand_id]["shelf"].values())

    def parent(ref: str) -> str | None:
        """Контролирующий владелец из принятой сборки."""
        if d.orgs[ref].get("combined_parent"):
            return d.orgs[ref]["combined_parent"]
        if any("control" in o for o in d.orgs[ref]["owners"]):
            return next((o["ref"] for o in d.orgs[ref]["owners"] if o.get("control")), None)
        # В старой выгрузке признак есть только у списка дочерних компаний.
        inside = [o for o in d.orgs[ref]["owners"] if o["level"] != "unconfirmed"
                  and ref in d.orgs.get(o["ref"], {}).get("children", ())]
        if not inside:
            return None
        return min(inside, key=lambda o: (-(o["share"] or 0), d.name(o["ref"]).casefold(), o["ref"]))["ref"]

    def node(ref: str, seen: set[str]) -> dict:
        children = []
        for child in sorted(d.orgs[ref]["children"], key=lambda c: (d.name(c).casefold(), c)):
            org = d.orgs.get(child)
            if child in seen or org is None or org["top"] != top or parent(child) != ref:
                continue  # цикл, пропавшее юрлицо, чужая группа, связь из одной статьи, другой родитель главнее
            seen.add(child)
            sub = node(child, seen)
            if sub["children"] and (highlight is None or _holds_highlight(sub)):
                children.append(sub)
        brands = sorted(starts.get(ref, []), key=lambda b: (-items(b), d.brands[b]["name"].casefold(), b))
        if highlight is not None:
            near = [b for b in brands if b != highlight][:NEAR] if highlight in brands else []
            brands = [b for b in brands if b == highlight or b in near]
        for brand_id in brands:
            children.append({"name": d.brands[brand_id]["name"], "url": d.brand_url(brand_id),
                             "kind": "hl" if brand_id == highlight else "brand", "children": []})
        return {"name": d.name(ref), "url": d.org_url(ref), "kind": "top" if ref == top else "org",
                "children": children}

    root = node(top, {top})
    return root if root["children"] else None


def fit(name: str) -> tuple[str, int]:
    """Подпись плашки (не длиннее MAX_LABEL знаков) и ширина плашки под неё."""
    label = name if len(name) <= MAX_LABEL else name[:MAX_LABEL - 1] + "…"
    return label, min(MAX_WIDTH, round(7.6 * len(label) + 26))


def pill(n: dict) -> str:
    """Плашка узла со ссылкой: нужны name, label, kind, url, x, y, w. note (доля владельца на карте) стоит в плашке
    после названия."""
    radius = 14 if n["kind"] in ("brand", "hl", "lost") else 7
    note = f'<tspan class="note" dx="8">{escape(n["note"])}</tspan>' if n.get("note") else ""
    body = (f'<g class="n-{n["kind"]}"><title>{escape(n["name"])}</title>'
            f'<rect x="{n["x"]:g}" y="{n["y"]:g}" width="{n["w"]}" height="{HEIGHT}" rx="{radius}"/>'
            f'<text x="{n["x"] + 13:g}" y="{n["y"] + HEIGHT / 2:g}">{escape(n["label"])}{note}</text></g>')
    return f'<a href="{escape(n["url"])}">{body}</a>' if n["url"] else body


def draw(root: dict) -> tuple[str, float, float]:
    """Дерево слева направо: столбец на уровень, строка на лист. Возвращает разметку без <svg>, ширину и высоту;
    узлам дописываются label, w, x, y. Плашка владельца шире обычной — TOP_SLACK; note (его доля на карте) — ещё
    место под неё."""
    widths: dict[int, int] = defaultdict(int)
    cursor = [0]

    def measure(n: dict, depth: int) -> None:
        n["label"], n["w"] = fit(n["name"])
        if n["kind"] in ("top", "hl"):  # запас под жирное название и, если есть доля, место под неё
            n["w"] += len(n["label"]) + TOP_SLACK
            if n.get("note"):
                n["w"] += round(7.6 * (len(n["note"]) + 1))
        widths[depth] = max(widths[depth], n["w"])
        for child in n["children"]:
            measure(child, depth + 1)

    def place(n: dict, depth: int) -> float:
        n["x"] = sum(widths[i] + GAP for i in range(depth))
        if n["children"]:
            ys = [place(child, depth + 1) for child in n["children"]]
            n["y"] = (ys[0] + ys[-1]) / 2
        else:
            n["y"] = cursor[0]
            cursor[0] += ROW
        return n["y"]

    parts: list[str] = []
    right = [0]

    def node(n: dict) -> None:
        right[0] = max(right[0], n["x"] + n["w"])
        for child in n["children"]:
            x1, y1, x2, y2 = n["x"] + n["w"], n["y"] + HEIGHT / 2, child["x"], child["y"] + HEIGHT / 2
            mid = (x1 + x2) / 2
            parts.append(f'<path class="link" d="M{x1:g} {y1:g}C{mid:g} {y1:g} {mid:g} {y2:g} {x2:g} {y2:g}"/>')
        for child in n["children"]:
            node(child)
        parts.append(pill(n))

    measure(root, 0)
    place(root, 0)
    node(root)
    return "".join(parts), right[0], max(cursor[0] - ROW + HEIGHT, HEIGHT)


def svg(root: dict) -> Markup:
    """Схема группы — готовый SVG для страниц группы и бренда."""
    body, width, height = draw(root)
    width, height = width + 2, height + 2
    return Markup(f'<svg class="tree" aria-label="Схема группы" width="{width:g}" height="{height:g}" '
                  f'viewBox="-1 -1 {width:g} {height:g}">{body}</svg>')
