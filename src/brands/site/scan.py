"""Сканер штрихкода (/scan/): индекс /scan/brands.json — по нему scan.js сверяет марку из ответа Open Food Facts с
брендами сайта. Из Open Food Facts в индекс ничего не попадает."""
from __future__ import annotations

from brands.site.data import Data


def scan_index(d: Data) -> dict[str, dict]:
    """Ключ сравнения названия бренда (и каждого варианта написания) → n — название, u — страница, c — ниши,
    o — верхние владельцы [название, адрес]. Ключи — brands[].aliases выгрузки, то есть norm.match_key."""
    index = {}
    for b in sorted(d.brands.values(), key=lambda b: b["id"]):
        entry = {"n": b["name"], "u": d.brand_url(b["id"]),
                 "c": [d.categories[c]["name"] for c in b["categories"] if c in d.categories],
                 "o": [[d.name(top), d.group_url(top) or d.org_url(top)] for top in b["tops"]]}
        for key in b["aliases"]:
            index[key] = entry
    return index
