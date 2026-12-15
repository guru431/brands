"""Индекс поиска /search.json: бренды, юрлица и группы с написаниями латиницей и кириллицей."""
from __future__ import annotations

from brands.site import text
from brands.site.data import Data


def _variants(*names: str | None) -> str:
    return " ".join(dict.fromkeys(v for n in names if n for v in text.search_variants(n)))


def search_index(d: Data) -> list[dict]:
    """Запись: id, t — тип (b — бренд, o — юрлицо, g — группа), n — название, a — другие написания, i — ИНН,
    u — адрес, s — подпись (категории бренда, страна юрлица, число брендов группы)."""
    docs = []
    for b in sorted(d.brands.values(), key=lambda b: b["id"]):
        original = b.get("original_name", b["name"])
        labels = (n.strip("™®© ").strip() for n in (original, *b["aliases"]))
        short = sorted({n for n in labels if len(n) == 1})
        docs.append({"id": f"b:{b['id']}", "t": "b", "n": b["name"],
                     "a": _variants(b["name"], original, *short, *b["aliases"]),
                     "short": short,
                     "i": "", "u": d.brand_url(b["id"]),
                     "s": ", ".join(d.categories[c]["name"] for c in b["categories"] if c in d.categories)})
    for ref in sorted(d.orgs):
        org = d.orgs[ref]
        name = d.name(ref)  # читаемое написание; реестровое — среди написаний для поиска
        variants = _variants(name, org["name"], org["name_en"])
        docs.append({"id": f"o:{org['slug']}", "t": "o", "n": name, "legal": org["name"], "a": variants, "i": org["inn"] or "",
                     "u": d.org_url(ref), "s": text.country_name(org["country"])})
        if ref in d.groups:
            docs.append({"id": f"g:{org['slug']}", "t": "g", "n": name, "a": variants, "i": "",
                         "u": d.group_url(ref),
                         "s": text.plural(len(d.groups[ref]["brands"]), ("бренд", "бренда", "брендов"))})
    return docs
