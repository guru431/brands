"""Проверка цитат LLM и тип источника по домену."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit

from brands.norm import match_key, org_query

_PUNCT = str.maketrans({"«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "’": "'", "‘": "'", "—": "-",
                        "–": "-", " ": " "})
_GENERIC = {"холдинг", "холдингс", "holding", "holdings", "group", "группа", "компания", "company", "limited"}
_SECOND_LEVEL = {"co", "com", "org", "net", "msk", "spb", "gov", "edu"}
# Площадки, где сайт компании — лишь страница среди чужих: такой домен не делает страницы «отчётом компании».
PLATFORMS = {"vk.com", "vk.ru", "ok.ru", "t.me", "telegram.me", "google.com", "yandex.ru", "ya.ru", "tilda.ws",
             "tilda.ru", "wix.com", "wixsite.com", "facebook.com", "instagram.com", "youtube.com", "rutube.ru",
             "dzen.ru", "taplink.cc", "2gis.ru", "narod.ru", "ucoz.ru", "blogspot.com", "wordpress.com",
             "livejournal.com", "avito.ru", "ozon.ru", "wildberries.ru"}


def normalize_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").translate(_PUNCT).lower().replace("ё", "е")
    return re.sub(r"\s+", " ", s).strip()


def mention_tokens(name: str) -> list[str]:
    words = re.findall(r"[\w-]+", normalize_text(org_query(name)))
    return [w for w in words if len(w) >= 4 and w not in _GENERIC]


def verify_quote(quote: str, page_text: str, *, mentions=()) -> bool:
    """Цитата есть в тексте дословно (с точностью до пробелов, кавычек, регистра) и упоминает нужные имена."""
    q = normalize_text(quote)
    if len(q) < 20 or q not in normalize_text(page_text):
        return False
    for name in mentions:
        tokens = mention_tokens(name)
        if tokens and not any(t in q for t in tokens):
            return False
    return True


def mentions_any(text: str, names) -> bool:
    """В тексте есть слово хотя бы одного из названий — иначе verify_quote не примет ни одной цитаты о юрлице.
    Название без таких слов (короче 4 букв) не проверяется — как в verify_quote."""
    t = normalize_text(text)
    for name in names:
        tokens = mention_tokens(name)
        if not tokens or any(tok in t for tok in tokens):
            return True
    return False


def names_in_full(quote: str, names) -> bool:
    """Цитата называет юрлицо полностью (без ОПФ): одно общее слово с материнской компанией не в счёт."""
    q = match_key(quote)
    return any(key and key in q for key in (match_key(org_query(n)) for n in names))


def quote_ref(quote: str) -> str:
    """Цитата хранится хешем: в ней может встретиться имя человека."""
    return "sha256:" + hashlib.sha256(normalize_text(quote).encode("utf-8")).hexdigest()


def registrable_domain(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _SECOND_LEVEL and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def page_kind(url: str, websites: set[str], company_domains: frozenset[str]) -> str:
    domain = registrable_domain(url)
    return "company_report" if domain in company_domains or domain in websites else "press"


def org_websites(con: sqlite3.Connection) -> set[str]:
    out = set()
    for (site,) in con.execute("SELECT website FROM org WHERE website IS NOT NULL AND website != ''"):
        out.add(registrable_domain(site if "://" in site else f"https://{site}"))
    return out - PLATFORMS
