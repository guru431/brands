"""Сканер штрихкода (/scan/): индекс /scan/brands.json — по нему scan.js сверяет марку из ответа Open Food Facts с
брендами сайта. Из Open Food Facts в индекс ничего не попадает."""
from __future__ import annotations

from brands.site.data import Data
from brands.site.pages import answer_basis


def scan_index(d: Data) -> dict[str, list[dict]]:
    """Ключ сравнения названия бренда (и каждого варианта написания) → марки с этим ключом: n — название, u — страница,
    c — ниши, o — верхние владельцы [название, адрес]; a — «по данным на», s — устарело, m — по производителю, j —
    совместное владение (те же оговорки, что у ответа на карточке бренда: pages.answer_basis). Марок несколько у
    тёзок ([brand_namesakes]: название одно, на сайте — с разделом в скобках). Ключи — brands[].aliases выгрузки, то
    есть norm.match_key."""
    index: dict[str, list[dict]] = {}
    for b in sorted(d.brands.values(), key=lambda b: b["id"]):
        basis = answer_basis(b)
        entry = {"n": b["name"], "u": d.brand_url(b["id"]),
                 "c": [d.categories[c]["name"] for c in b["categories"] if c in d.categories],
                 "o": [[d.name(top), d.group_url(top) or d.org_url(top)] for top in b["tops"]
                       if not any(c["top"] == top and c.get("conflict") for c in b["chains"])],
                 "cf": basis["conflict"],
                 "a": basis["as_of"], "s": basis["stale"], "m": basis["by_maker"], "j": basis["joint"]}
        for key in b["aliases"]:
            index.setdefault(key, []).append(entry)
    return index
