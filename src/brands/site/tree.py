"""Схема группы: верхний владелец → юрлица группы → бренды; SVG рисуется при сборке (спецификация сайта 3, 5.9)."""
from __future__ import annotations

from collections import defaultdict

from markupsafe import Markup, escape

from brands.site.data import Data

ROW, GAP, HEIGHT, MAX_LABEL, MAX_WIDTH = 36, 46, 28, 32, 270


def group_tree(d: Data, top: str, highlight: str | None = None) -> dict | None:
    """Дерево группы; юрлицо без брендов под ним не показывается. Нечего показать — None."""
    if top not in d.orgs:
        return None
    starts: dict[str, list[str]] = defaultdict(list)  # юрлицо → бренды, цепочка которых начинается с него
    for brand_id in d.groups.get(top, {}).get("brands", []):
        for chain in d.brands.get(brand_id, {}).get("chains", []):
            if chain["top"] == top and brand_id not in starts[chain["start_ref"]]:
                starts[chain["start_ref"]].append(brand_id)

    def items(brand_id: str) -> int:
        return sum(d.brands[brand_id]["shelf"].values())

    def node(ref: str, seen: set[str]) -> dict:
        children = []
        for child in sorted(d.orgs[ref]["children"], key=lambda c: (d.name(c).casefold(), c)):
            org = d.orgs.get(child)
            edge = next((o for o in (org or {}).get("owners", []) if o["ref"] == ref), None)
            if child in seen or org is None or org["top"] != top or edge is None or edge["level"] == "unconfirmed":
                continue  # цикл, пропавшее юрлицо, чужая группа, связь из одной статьи
            seen.add(child)
            sub = node(child, seen)
            if sub["children"]:
                children.append(sub)
        for brand_id in sorted(starts.get(ref, []), key=lambda b: (-items(b), d.brands[b]["name"].casefold(), b)):
            children.append({"name": d.brands[brand_id]["name"], "url": d.brand_url(brand_id),
                             "kind": "hl" if brand_id == highlight else "brand", "children": []})
        return {"name": d.name(ref), "url": d.org_url(ref), "kind": "top" if ref == top else "org",
                "children": children}

    root = node(top, {top})
    return root if root["children"] else None


def svg(root: dict) -> Markup:
    """Дерево слева направо: столбец на уровень, строка на лист. Узлам дописываются label, w, x, y."""
    widths: dict[int, int] = defaultdict(int)
    cursor = [0]

    def measure(n: dict, depth: int) -> None:
        name = n["name"]
        n["label"] = name if len(name) <= MAX_LABEL else name[:MAX_LABEL - 1] + "…"
        n["w"] = min(MAX_WIDTH, round(7.6 * len(n["label"]) + 26))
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

    def draw(n: dict) -> None:
        right[0] = max(right[0], n["x"] + n["w"])
        for child in n["children"]:
            x1, y1, x2, y2 = n["x"] + n["w"], n["y"] + HEIGHT / 2, child["x"], child["y"] + HEIGHT / 2
            mid = (x1 + x2) / 2
            parts.append(f'<path class="link" d="M{x1:g} {y1:g}C{mid:g} {y1:g} {mid:g} {y2:g} {x2:g} {y2:g}"/>')
        for child in n["children"]:
            draw(child)
        radius = 14 if n["kind"] in ("brand", "hl") else 7
        body = (f'<g class="n-{n["kind"]}"><title>{escape(n["name"])}</title>'
                f'<rect x="{n["x"]:g}" y="{n["y"]:g}" width="{n["w"]}" height="{HEIGHT}" rx="{radius}"/>'
                f'<text x="{n["x"] + 13:g}" y="{n["y"] + HEIGHT / 2:g}">{escape(n["label"])}</text></g>')
        parts.append(f'<a href="{escape(n["url"])}">{body}</a>' if n["url"] else body)

    measure(root, 0)
    place(root, 0)
    draw(root)
    width, height = right[0] + 2, max(cursor[0] - ROW + HEIGHT, HEIGHT) + 2
    return Markup(f'<svg class="tree" role="img" aria-label="Схема группы" width="{width:g}" height="{height:g}" '
                  f'viewBox="-1 -1 {width:g} {height:g}">{"".join(parts)}</svg>')
