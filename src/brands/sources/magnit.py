"""Каталог «Магнита»: ссылки на товары в категории и JSON-LD Product в карточке."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from brands.pagetext import html_text
from brands.persons import is_individual, mask_person_inns

BASE = "https://magnit.ru"
_PRODUCT_RE = re.compile(r'href="(/product/\d+-[^"?#]+)')
_PRODUCT_PATH = re.compile(r"^/product/(\d+)(?:-[^/]+)?/?$")
_EMPTY_CATEGORY = re.compile(r"в этой категории (?:пока )?нет товаров|в категории пока нет товаров", re.I)
_LDJSON_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
_NUXT_RE = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)
_NUXT_REFS = ("Ref", "ShallowRef", "Reactive", "ShallowReactive")
# Поля Product, которые читает parse_product; отзывы (review — с именами авторов), цены и остальное не хранятся.
_KEEP = ("@id", "name", "sku", "url", "brand", "manufacturer")
INDIVIDUAL = "индивидуальный предприниматель"


@dataclass(frozen=True)
class ShelfProduct:
    sku: str
    name: str
    brand: str
    manufacturer: str | None
    url: str


def category_url(path: str, *, shop: str, shop_type: str, page: int) -> str:
    """Параметр shopCode магазин не выбирает (это делает cookie, см. shop_cookie): он нужен, чтобы у каталога каждого
    магазина был свой адрес — и своя запись в дисковом кеше."""
    url = f"{BASE}/catalog/{path}?shopCode={shop}&shopType={shop_type}"
    return url if page == 1 else f"{url}&page={page}"


def page_shop(html: str) -> str | None:
    """Код магазина из данных Nuxt: выбранный магазин и прежние варианты разметки."""
    m = _NUXT_RE.search(html)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    for key in ("goodsShopCode", "$sselectedStore", "$srequestShopCode"):
        entry = next((item for item in data if isinstance(item, dict) and key in item), None)
        if entry is not None:
            value = _nuxt_value(data, entry[key])
            if key == "$sselectedStore":
                for field in ("externalId", "storeCode"):
                    if not isinstance(value, dict):
                        return None
                    value = _nuxt_value(data, value.get(field))
            return value if isinstance(value, str) else None
    return None


def _nuxt_value(data: list, index: object) -> object:
    """Nuxt хранит значения в плоском массиве и может оборачивать ссылку в ["Ref", номер]."""
    visited = set()
    while type(index) is int and 0 <= index < len(data) and index not in visited:
        visited.add(index)
        value = data[index]
        if not (isinstance(value, list) and len(value) == 2 and value[0] in _NUXT_REFS):
            return value
        index = value[1]
    return None


def shop_cookie(shop: str) -> dict[str, str]:
    """Магазин каталога выбирает cookie shopCode (код в кавычках), а не параметр адреса: без неё magnit.ru отдаёт
    магазин по умолчанию 992301 при любом shopCode в адресе (проверено 2026-10-10). Карточке товара она не нужна."""
    return {"Cookie": f"shopCode=%22{shop}%22"}


def product_url(path: str, *, shop: str, shop_type: str) -> str:
    return f"{BASE}{path}?shopCode={shop}&shopType={shop_type}"


def parse_category(html: str) -> list[str]:
    seen: list[str] = []
    for path in _PRODUCT_RE.findall(html):
        if path not in seen:
            seen.append(path)
    return seen


def empty_category(html: str) -> bool:
    return bool(_EMPTY_CATEGORY.search(html_text(html.encode("utf-8"), "utf-8")))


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


def unsafe_path(value: str) -> bool:
    text = unquote(value)
    return is_individual(text) or mask_person_inns(text) != text


def product_only(body: bytes) -> bytes:
    """Карточка товара → только JSON-LD Product с полями из _KEEP, в той же разметке (parse_product разбирает её
    как прежде). Отзывы и вся остальная страница в кеш и в source не попадают, ФИО предпринимателя-производителя
    заменяется подписью. Повторное применение ничего не меняет; нет Product — пустое тело."""
    blocks = []
    for product in _ld_products(body.decode("utf-8", errors="replace")):
        kept = {"@type": "Product"}
        for key in _KEEP:
            value = product.get(key)
            if key in ("brand", "manufacturer"):
                value = _name(value)
            if isinstance(value, str) or (key == "sku" and type(value) is int):
                if key in ("brand", "name") and is_individual(value):
                    continue
                if key in ("url", "@id") and unsafe_path(value):
                    continue
                clean = mask_person_inns(str(value))
                if clean != str(value):
                    if key == "manufacturer":
                        kept[key] = INDIVIDUAL
                    elif key == "name":
                        kept[key] = clean
                    continue
                kept[key] = value
        if is_individual(_name(kept.get("manufacturer"))):
            kept["manufacturer"] = INDIVIDUAL
        data = json.dumps(kept, ensure_ascii=False).replace("</", "<\\/")
        blocks.append(f'<script type="application/ld+json">{data}</script>'.encode("utf-8"))
    return b"".join(blocks)


def parse_product(html: str, *, path: str | None = None, expected_sku: str | None = None) -> ShelfProduct | None:
    candidates = []
    for product in _ld_products(html):
        brand, sku = _name(product.get("brand")) or "", str(product.get("sku") or "").strip()
        if not sku:
            continue
        url = str(product.get("url") or product.get("@id") or "").split("?")[0]
        candidates.append(ShelfProduct(sku, str(product.get("name") or "").strip(), brand,
                                       _name(product.get("manufacturer")), url))
    candidates = list(dict.fromkeys(candidates))
    if path is None:
        return next((candidate for candidate in candidates if candidate.brand), None)
    match = _PRODUCT_PATH.fullmatch(path)
    if match is None:
        return None
    requested_sku = expected_sku or match[1]
    canonical = []
    same_code = []
    for candidate in candidates:
        try:
            address = urlsplit(candidate.url)
        except ValueError:
            continue
        if address.netloc not in ("", "magnit.ru", "www.magnit.ru"):
            continue
        if address.path.rstrip("/") == path.rstrip("/"):
            canonical.append(candidate)
        elif (renamed := _PRODUCT_PATH.fullmatch(address.path)) and renamed[1] == match[1] and candidate.sku == requested_sku:
            same_code.append(candidate)
    exact = [candidate for candidate in canonical if candidate.sku == requested_sku]
    if len(exact) == 1:
        return exact[0]
    if expected_sku is not None and len(canonical) == 1:
        return canonical[0]
    if not canonical and len(same_code) == 1:
        return same_code[0]
    without_url = [candidate for candidate in candidates if not candidate.url and candidate.sku == requested_sku]
    return without_url[0] if not canonical and len(without_url) == 1 else None
