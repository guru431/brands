"""Каталог «Магнита»: ссылки на товары в категории и JSON-LD Product в карточке."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

BASE = "https://magnit.ru"
_PRODUCT_RE = re.compile(r'href="(/product/\d+-[^"?#]+)')
_LDJSON_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)


@dataclass(frozen=True)
class ShelfProduct:
    sku: str
    name: str
    brand: str
    manufacturer: str | None
    url: str


def category_url(path: str, *, shop: str, shop_type: str, page: int) -> str:
    url = f"{BASE}/catalog/{path}?shopCode={shop}&shopType={shop_type}"
    return url if page == 1 else f"{url}&page={page}"


def product_url(path: str, *, shop: str, shop_type: str) -> str:
    return f"{BASE}{path}?shopCode={shop}&shopType={shop_type}"


def parse_category(html: str) -> list[str]:
    seen: list[str] = []
    for path in _PRODUCT_RE.findall(html):
        if path not in seen:
            seen.append(path)
    return seen


def _ld_products(html: str) -> Iterator[dict]:
    for match in _LDJSON_RE.finditer(html):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "Product":
                yield item


def _name(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) and value.strip() else None


def parse_product(html: str) -> ShelfProduct | None:
    for product in _ld_products(html):
        brand, sku = _name(product.get("brand")), str(product.get("sku") or "").strip()
        if not brand or not sku:
            return None
        url = str(product.get("url") or product.get("@id") or "").split("?")[0]
        return ShelfProduct(sku, str(product.get("name") or "").strip(), brand, _name(product.get("manufacturer")),
                            url)
    return None
