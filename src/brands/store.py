"""Единственный путь записи фактов: источники, утверждения, юрлица, бренды."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from brands import clock
from brands.db import tx
from brands.fsutil import write_atomic
from brands.norm import latin_lookalikes, match_key, slugify
from brands.persons import find_leaks, is_individual, is_person_inn

SOURCE_KINDS = ("registry", "company_report", "press", "retailer")
RELATIONS = ("uses_trademark", "holder", "manufacturer", "owner", "sold_in", "chain_end")
END_CODES = ("persons", "ao_not_disclosed", "access_restricted", "foreign_untraced",
             "public_company", "state", "fund", "not_researched")
_REF_RE = re.compile(r"^(brand|org|tm|retailer|end):\S+$")


class StoreError(ValueError):
    pass


@dataclass
class Org:
    id: str
    name: str
    kind: str
    country: str | None = None
    country_raw: str | None = None
    inn: str | None = None
    ogrn: str | None = None
    lei: str | None = None
    reg_no: str | None = None
    name_en: str | None = None
    opf_code: str | None = None
    okved: str | None = None
    website: str | None = None
    status: str | None = None  # знает только выписка самого юрлица; None — не менять (новое юрлицо — active)


def ref(kind: str, ident: str) -> str:
    return f"{kind}:{ident}"


def ru_org_id(inn: str) -> str:
    inn = (inn or "").strip()
    if len(inn) != 10 or not inn.isascii() or not inn.isdigit():
        raise StoreError(f"ИНН юрлица должен состоять из 10 цифр: {inn!r}")
    return f"ru:{inn}"


def _reg_key(reg_no: str) -> str:
    """Рег. номер для сравнения и для id: без пробелов, похожие кириллические и греческие буквы — латиницей."""
    return re.sub(r"\s+", "", latin_lookalikes(reg_no))


def foreign_org_id(*, country: str | None, reg_no: str | None = None, lei: str | None = None,
                   name: str | None = None) -> str:
    cc = (country or "ZZ").upper()
    if not re.fullmatch("[A-Z]{2}", cc) or lei is not None and not re.fullmatch("[A-Z0-9]{20}", lei):
        raise StoreError("неверная страна или LEI")
    if reg_no:
        return f"xx:{cc}:{_reg_key(reg_no)}"
    if lei:
        return f"lei:{lei}"
    if name and match_key(name):
        return f"nm:{cc}:{match_key(name)}"
    raise StoreError("для иностранного юрлица нужен рег. номер, LEI или название")


def add_source(con: sqlite3.Connection, *, url: str, kind: str, publisher: str, content: bytes,
               published_at: str | None = None, retrieved_at: str | None = None) -> int:
    if kind not in SOURCE_KINDS:
        raise StoreError(f"неизвестный тип источника: {kind}")
    sha = hashlib.sha256(content).hexdigest()
    with tx(con):
        seen = con.execute(
            "INSERT INTO source(url, kind, publisher, published_at, retrieved_at, content_sha256) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(url, content_sha256) DO UPDATE SET retrieved_at = excluded.retrieved_at "
            "WHERE excluded.retrieved_at >= source.retrieved_at RETURNING id",
            (url, kind, publisher, published_at, retrieved_at or clock.now_iso(), sha),
        ).fetchone()
        if seen:
            con.execute("INSERT OR REPLACE INTO source_observation(source_id) VALUES (?)", (seen[0],))
            return int(seen[0])
        row = con.execute("SELECT id FROM source WHERE url = ? AND content_sha256 = ?", (url, sha)).fetchone()
        return int(row["id"])


def same_share(a: float | None, b: float | None) -> bool:
    """Доли совпадают: обе не указаны или обе числа с разницей меньше 0,01; число против «не указана» — нет."""
    return a is b is None or (a is not None and b is not None and abs(a - b) < 0.01)


def document_share(values) -> float | None:
    numbers = [n for n in values if n is not None]
    return min(numbers) if numbers and same_share(min(numbers), max(numbers)) else None


REREAD_DETAIL = "повторное чтение той же версии источника этого не подтвердило"


@contextmanager
def reread(con: sqlite3.Connection, url: str, content: bytes) -> Iterator[dict[tuple[str, str, str], float | None]]:
    """Чтение источника, который, возможно, уже записан той же версией (url, sha256): add_source сдвинет её
    retrieved_at, и прежние опровержения перепроверки перестанут действовать (resolve.load_claims). Шаг кладёт в
    выданный словарь, что утверждает это чтение: (субъект, отношение, объект) → доля. Утверждения версии,
    опровергнутые до сдвига, которые чтение не повторило с той же долей, получают новую строку claim_check
    «refuted» — иначе неизменная страница через месяц вернула бы опровергнутую долю. Оборачивает add_source и
    запись утверждений внутри транзакции шага."""
    refuted = con.execute(
        "SELECT c.id, c.subject, c.relation, c.object, c.share_exact FROM claim c JOIN source s ON s.id = c.source_id "
        "WHERE s.url = ? AND s.content_sha256 = ? AND (SELECT k.result FROM claim_check k WHERE k.claim_id = c.id "
        "AND k.checked_at >= s.retrieved_at ORDER BY k.id DESC LIMIT 1) = 'refuted'",
        (url, hashlib.sha256(content).hexdigest())).fetchall()
    stated: dict[tuple[str, str, str], float | None] = {}
    yield stated
    now = clock.now_iso()
    kept = [r["id"] for r in refuted if not ((r["subject"], r["relation"], r["object"]) in stated and same_share(
        stated[(r["subject"], r["relation"], r["object"])], r["share_exact"]))]
    con.executemany("INSERT INTO claim_check(claim_id, checked_at, result, detail) VALUES (?, ?, 'refuted', ?)",
                    [(claim_id, now, REREAD_DETAIL) for claim_id in kept])


def add_claim(con: sqlite3.Connection, *, subject: str, relation: str, obj: str, source_id: int, method: str,
              share_exact: float | None = None, share_min: float | None = None, share_max: float | None = None,
              valid_from: str | None = None, valid_to: str | None = None, quote: str | None = None,
              confidence: float | None = None) -> int | None:
    fields = (subject, obj, quote or "", valid_from or "", valid_to or "")
    if find_leaks(fields) or any(map(is_individual, fields)):
        raise StoreError("признаки физлица в утверждении")
    if relation not in RELATIONS:
        raise StoreError(f"неизвестное отношение: {relation}")
    for value in (subject, obj):
        if not _REF_RE.match(value):
            raise StoreError(f"неверная ссылка: {value!r}")
    if obj.startswith("end:") != (relation == "chain_end"):
        raise StoreError("chain_end допускается только с объектом end:<код>")
    if obj.startswith("end:") and obj[4:] not in END_CODES:
        raise StoreError(f"неизвестный код конца цепочки: {obj}")
    if method not in ("parser", "llm"):
        raise StoreError(f"неизвестный способ: {method}")
    if method == "llm" and relation in ("owner", "chain_end", "uses_trademark") and not quote:
        raise StoreError("утверждение LLM без проверенной цитаты")
    for share in (share_exact, share_min, share_max):
        if share is not None and not 0 <= share <= 100:
            raise StoreError(f"доля вне 0..100: {share}")
    cur = con.execute(
        "INSERT OR IGNORE INTO claim(subject, relation, object, share_exact, share_min, share_max, valid_from, "
        "valid_to, source_id, method, quote, confidence, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (subject, relation, obj, share_exact, share_min, share_max, valid_from, valid_to, source_id, method,
         quote, confidence, clock.now_iso()),
    )
    return cur.lastrowid if cur.rowcount else None


def upsert_org(con: sqlite3.Connection, org: Org) -> str:
    if org.kind not in ("ru", "foreign"):
        raise StoreError(f"неизвестный вид юрлица: {org.kind}")
    if org.inn and is_person_inn(org.inn):
        raise StoreError("ИНН физлица не сохраняется")
    fields = (org.name, org.name_en, org.id, org.reg_no, org.inn, org.ogrn, org.lei, org.website, org.country_raw)
    if find_leaks(filter(None, fields)) or is_individual(org.name) or is_individual(org.name_en):
        raise StoreError("признаки физлица в записи юрлица")
    if org.kind == "ru" and org.id != ru_org_id(org.inn or ""):
        raise StoreError(f"id российского юрлица должен быть ru:<ИНН>: {org.id}")
    con.execute(
        "INSERT INTO org(id, name, name_en, kind, country, country_raw, inn, ogrn, lei, reg_no, opf_code, okved, "
        "website, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, 'active'), ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
        "name_en = COALESCE(excluded.name_en, org.name_en), country = COALESCE(excluded.country, org.country), "
        "country_raw = COALESCE(excluded.country_raw, org.country_raw), ogrn = COALESCE(excluded.ogrn, org.ogrn), "
        "lei = COALESCE(excluded.lei, org.lei), reg_no = COALESCE(excluded.reg_no, org.reg_no), "
        "opf_code = COALESCE(excluded.opf_code, org.opf_code), okved = COALESCE(excluded.okved, org.okved), "
        "website = COALESCE(excluded.website, org.website), status = COALESCE(?, org.status), "
        "updated_at = excluded.updated_at",
        (org.id, org.name, org.name_en, org.kind, org.country, org.country_raw, org.inn, org.ogrn, org.lei,
         org.reg_no, org.opf_code, org.okved, org.website, org.status, clock.now_iso(), org.status),
    )
    return org.id


def find_foreign_org(con: sqlite3.Connection, country: str | None, reg_no: str | None) -> str | None:
    """Иностранное юрлицо с тем же рег. номером в той же стране, какими бы буквами номер ни был записан: у юрлиц,
    заведённых до приведения номера к латинице, id остаётся прежним (с кириллицей или греческими буквами)."""
    if not reg_no:
        return None
    rows = con.execute("SELECT id, reg_no FROM org WHERE kind = 'foreign' AND reg_no IS NOT NULL AND country IS ? "
                       "ORDER BY id", (country,))
    return next((row["id"] for row in rows if _reg_key(row["reg_no"]) == _reg_key(reg_no)), None)


def find_org_by_name(con: sqlite3.Connection, name: str, country: str | None) -> str | None:
    matches = foreign_org_matches(con, name, country)
    return matches[0] if len(matches) == 1 else None


def foreign_org_matches(con: sqlite3.Connection, name: str, country: str | None) -> list[str]:
    key = match_key(name)
    if not key:
        return []
    rows = con.execute("SELECT id, name, name_en, country FROM org WHERE kind = 'foreign'")
    matches = []
    for row in rows:
        if country and row["country"] != country:
            continue
        if key in (match_key(row["name"]), match_key(row["name_en"] or "")):
            matches.append(row["id"])
    return matches


def _new_brand(con: sqlite3.Connection, name: str, key: str, category_id: str, created_at: str,
               section: str | None = None) -> str:
    base = slugify(name) if section is None else f"{slugify(name)}-{section}"
    brand_id = base
    # Старые ссылки из жалоб на слитые варианты тоже должны оставаться однозначными.
    def occupied(slug):
        return con.execute("SELECT 1 FROM brand WHERE id = ? UNION ALL SELECT 1 FROM brand_merge WHERE old_id = ?",
                           (slug, slug)).fetchone()

    if occupied(brand_id):
        base = brand_id = f"{base}-{category_id}"
    n = 2
    while occupied(brand_id):
        brand_id, n = f"{base}-{n}", n + 1
    con.execute("INSERT INTO brand(id, name, norm, created_at) VALUES (?, ?, ?, ?)",
                (brand_id, name.strip(), key, created_at))
    con.execute("INSERT INTO brand_alias(alias_norm, brand_id) VALUES (?, ?)", (key, brand_id))
    return brand_id


def namesake_key(key: str, section: str | None) -> str:
    """Ключ бренда-тёзки в brand_alias: «ключ@раздел»; match_key даёт только [a-z0-9] — с настоящим ключом не совпадёт."""
    return f"{key}@{section}" if section else key


def upsert_brand(con: sqlite3.Connection, name: str, category_id: str, section: str | None = None) -> str:
    """section — раздел, где под этим названием другая марка ([brand_namesakes]): бренд ищется и заводится по
    составному ключу, id — с суффиксом раздела."""
    key = match_key(name)
    if not key:
        raise StoreError(f"пустое название бренда: {name!r}")
    key = namesake_key(key, section)
    row = con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ?", (key,)).fetchone()
    brand_id = row["brand_id"] if row else _new_brand(con, name, key, category_id, clock.now_iso(), section)
    con.execute("INSERT OR IGNORE INTO brand_category(brand_id, category_id) VALUES (?, ?)", (brand_id, category_id))
    return brand_id


def enqueue_recheck(con: sqlite3.Connection, key: str, requested: str) -> None:
    subject, rest = key.split("|", 1)
    if subject.startswith("brand:"):
        merged = con.execute("SELECT brand_id FROM brand_merge WHERE old_id = ?", (subject[6:],)).fetchone()
        if merged:
            key = f"brand:{merged[0]}|{rest}"
    con.execute("INSERT INTO recheck(edge_key, requested_at) VALUES (?, ?) ON CONFLICT(edge_key) DO "
                "UPDATE SET requested_at = CASE WHEN done_at IS NULL THEN min(requested_at, excluded.requested_at) "
                "ELSE excluded.requested_at END, done_at = NULL, result = NULL", (key, requested))


def _clean_declarations(con, brand_id):
    for table in ("declaration_match", "declaration_role", "declaration_transfer", "declaration_support"):
        extra = {
            "declaration_transfer": "AND k.outcome = 'new_section' AND d.origin != d.brand_id",
            "declaration_role": "AND d.source_id = k.source_id AND d.number = k.decl_no",
            "declaration_match": "AND k.outcome IN ('confirmed', 'replaced', 'new', 'foreign')",
        }.get(table, "")
        con.execute(f"DELETE FROM {table} AS d WHERE brand_id = ? AND NOT EXISTS (SELECT 1 FROM maker_check k "
                    f"WHERE k.brand_id = d.brand_id AND k.name_norm = d.name_norm {extra})", (brand_id,))
    con.execute("DELETE FROM maker_check AS k WHERE brand_id = ? AND outcome = 'new_section' AND NOT EXISTS ("
                "SELECT 1 FROM declaration_transfer d WHERE d.brand_id = k.brand_id AND d.name_norm = k.name_norm)",
                (brand_id,))


def _move_brand(con: sqlite3.Connection, old: str, new: str) -> None:
    """Всё, что записано о бренде old, переходит к бренду new; old удаляется."""
    con.execute("UPDATE brand_merge SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("INSERT INTO brand_merge VALUES (?, ?)", (old, new))
    for key, requested in con.execute("SELECT edge_key, requested_at FROM recheck WHERE done_at IS NULL "
                                      "AND instr(edge_key, ?) = 1", (f"brand:{old}|",)).fetchall():
        enqueue_recheck(con, key, requested)
        con.execute("DELETE FROM recheck WHERE edge_key = ?", (key,))
    con.execute("UPDATE shelf_item SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("INSERT OR IGNORE INTO brand_category(brand_id, category_id) "
                "SELECT ?, category_id FROM brand_category WHERE brand_id = ?", (new, old))
    con.execute("DELETE FROM brand_category WHERE brand_id = ?", (old,))
    con.execute("UPDATE OR IGNORE claim SET subject = ? WHERE subject = ?", (ref("brand", new), ref("brand", old)))
    # осталось то, что у new уже есть: то же утверждение того же источника — оно и его перепроверки лишние
    con.execute("DELETE FROM claim_check WHERE claim_id IN (SELECT id FROM claim WHERE subject = ?)",
                (ref("brand", old),))
    con.execute("DELETE FROM claim WHERE subject = ?", (ref("brand", old),))
    # Прямое подтверждение сохраняется, даже если его вариант проверяли раньше косвенного.
    con.execute("DELETE FROM maker_check AS n WHERE n.brand_id = ? AND EXISTS ("
                "SELECT 1 FROM maker_check o WHERE o.brand_id = ? AND o.name_norm = n.name_norm "
                "AND o.outcome IN ('confirmed', 'replaced', 'new') "
                "AND n.outcome NOT IN ('confirmed', 'replaced', 'new'))", (new, old))
    _clean_declarations(con, new)
    con.execute("UPDATE OR IGNORE maker_check SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("DELETE FROM maker_check WHERE brand_id = ?", (old,))
    con.execute("INSERT OR IGNORE INTO declaration_role SELECT ?, name_norm, number, source_id, role "
                "FROM declaration_role WHERE brand_id = ?", (new, old))
    con.execute("DELETE FROM declaration_role WHERE brand_id = ?", (old,))
    con.execute("UPDATE OR REPLACE declaration_support SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("UPDATE OR REPLACE declaration_support SET origin = ? WHERE origin = ?", (new, old))
    con.execute("UPDATE OR IGNORE declaration_transfer SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("UPDATE declaration_transfer SET origin = ? WHERE origin = ?", (new, old))
    con.execute("UPDATE OR IGNORE declaration_match SET brand_id = ? WHERE brand_id = ?", (new, old))
    _clean_declarations(con, new)
    con.execute("UPDATE brand_alias SET brand_id = ? WHERE brand_id = ?", (new, old))
    con.execute("DELETE FROM brand WHERE id = ?", (old,))


def merge_brand_variants(con: sqlite3.Connection, variants: Mapping[str, str]) -> list[str]:
    """Варианты написания одной марки ([brand_variants] конфига: ключ сравнения варианта → название бренда). Бренд,
    заведённый под вариантом, сливается с брендом: товары полки, ниши и утверждения переходят к нему, ключ варианта
    становится его вторым alias. Бренда с верным написанием ещё нет — он заводится. Прежние сборки и журнал
    изменений не переписываются. Возвращает id слитых брендов (их больше нет)."""
    def brand_of(key: str) -> str | None:
        row = con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ?", (key,)).fetchone()
        return row["brand_id"] if row else None

    merged = []
    for variant, name in variants.items():
        old, brand_id = brand_of(variant), brand_of(match_key(name))
        if old == brand_id:  # уже слиты — или ни варианта, ни бренда ещё не видели
            continue
        if old is None:  # вариант ещё не встречался: его карточки сразу пойдут бренду
            con.execute("INSERT INTO brand_alias(alias_norm, brand_id) VALUES (?, ?)", (variant, brand_id))
            continue
        if brand_id is None:
            created, category = con.execute(
                "SELECT b.created_at, (SELECT MIN(category_id) FROM brand_category WHERE brand_id = b.id) "
                "FROM brand b WHERE b.id = ?", (old,)).fetchone()
            brand_id = _new_brand(con, name, match_key(name), category or old, created)
        _move_brand(con, old, brand_id)
        merged.append(old)
    return merged


def namesake_pairs(con: sqlite3.Connection) -> list[tuple[str, str]]:
    """Все отделённые тёзки в базе — пары (прежний, отделённый) по составным ключам brand_alias."""
    return [(r["old"], r["new"]) for r in con.execute(
        "SELECT o.brand_id AS old, n.brand_id AS new FROM brand_alias n "
        "JOIN brand_alias o ON o.alias_norm = substr(n.alias_norm, 1, instr(n.alias_norm, '@') - 1) "
        "WHERE n.alias_norm LIKE '%@%' ORDER BY n.alias_norm")]


def split_namesakes(con: sqlite3.Connection, namesakes: Mapping[str, frozenset[str]],
                    section_of: Callable[[str], str]) -> list[tuple[str, str]]:
    """Тёзки ([brand_namesakes]: ключ сравнения названия → разделы, где под ним другая марка). Товары прежнего бренда из
    такого раздела переходят к бренду тёзки (составной ключ namesake_key; нет — заводится с названием и датой
    прежнего) вместе с утверждениями, чей источник — карточка товара тёзки (любая версия страницы), и нишами; у
    прежнего уходят ниши раздела, где его товаров больше нет. Утверждения из других источников остаются у прежнего.
    Возвращает пары (прежний, отделённый) — где что-то изменилось; повторный запуск ничего не делает: новые карточки
    раздела полка сразу отдаёт тёзке."""
    pairs = []
    for key, sections in namesakes.items():
        row = con.execute("SELECT b.id, b.name, b.created_at FROM brand_alias a JOIN brand b ON b.id = a.brand_id "
                          "WHERE a.alias_norm = ?", (key,)).fetchone()
        if row is None:
            continue
        old = row["id"]
        items = con.execute("SELECT retailer, sku, category_id, manufacturer_norm FROM shelf_item WHERE brand_id = ?",
                            (old,)).fetchall()
        for section in sorted(sections):
            moved = [r for r in items if section_of(r["category_id"]) == section]
            target = con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ?",
                                 (namesake_key(key, section),)).fetchone()
            if not moved and target is None:
                continue
            new = target["brand_id"] if target else _new_brand(
                con, row["name"], namesake_key(key, section), moved[0]["category_id"], row["created_at"], section)
            con.executemany("UPDATE shelf_item SET brand_id = ? WHERE retailer = ? AND sku = ?",
                            [(new, r["retailer"], r["sku"]) for r in moved])
            # сверка пар с реестром деклараций идёт за товарами: у тёзки тот же ключ бренда и та же этикетка — исход тот
            # же; у прежнего остаются только пары, чьи товары у него ещё есть
            con.executemany("INSERT OR IGNORE INTO maker_check(brand_id, name_norm, outcome, inn, foreign_name, decl_no, "
                            "source_id, org_id, rejected, rejected_at, checked_at) SELECT ?, name_norm, outcome, inn, "
                            "foreign_name, decl_no, source_id, org_id, rejected, rejected_at, checked_at FROM maker_check "
                            "WHERE brand_id = ? AND name_norm = ? AND outcome != 'new_section'",
                            [(new, old, norm) for norm in {r["manufacturer_norm"] for r in moved} if norm])
            con.execute("INSERT OR IGNORE INTO declaration_role SELECT ?, r.name_norm, r.number, r.source_id, r.role "
                        "FROM declaration_role r JOIN maker_check k ON k.brand_id = ? AND k.name_norm = r.name_norm "
                        "AND k.decl_no = r.number AND k.source_id = r.source_id WHERE r.brand_id = ?", (new, new, old))
            con.execute("INSERT OR IGNORE INTO declaration_match SELECT ?, d.name_norm, d.kind "
                        "FROM declaration_match d JOIN maker_check k ON k.brand_id = ? AND k.name_norm = d.name_norm "
                        "WHERE d.brand_id = ?", (new, new, old))
            con.execute("INSERT OR IGNORE INTO claim(subject, relation, object, share_exact, share_min, share_max, "
                        "valid_from, valid_to, source_id, method, quote, confidence, observed_at) "
                        "SELECT ?, c.relation, c.object, c.share_exact, c.share_min, c.share_max, c.valid_from, c.valid_to, "
                        "c.source_id, c.method, c.quote, c.confidence, c.observed_at FROM claim c "
                        "JOIN source s ON s.id = c.source_id "
                        "JOIN maker_check k ON k.brand_id = ? AND 'org:' || k.org_id = c.object "
                        "AND k.source_id = c.source_id WHERE c.subject = ? AND c.relation = 'manufacturer' "
                        "AND (SELECT result FROM claim_check WHERE claim_id = c.id AND checked_at >= s.retrieved_at "
                        "ORDER BY id DESC LIMIT 1) IS NOT 'refuted'",
                        (ref("brand", new), new, ref("brand", old)))
            con.execute("DELETE FROM maker_check WHERE brand_id = ? AND NOT EXISTS (SELECT 1 FROM shelf_item s "
                        "WHERE s.brand_id = maker_check.brand_id AND s.manufacturer_norm = maker_check.name_norm)", (old,))
            _clean_declarations(con, old)
            # утверждения прежнего бренда с карточек товаров тёзки — и только что перенесённых, и тех, что полка уже
            # отдала тёзке, прочитав карточку после записи в конфиг; любой версии страницы (источник того же адреса)
            cards = ("SELECT source_id FROM shelf_item WHERE brand_id = :new "
                     "UNION SELECT s.id FROM source s JOIN shelf_item i ON i.url = s.url WHERE i.brand_id = :new")
            args = {"new": new, "to": ref("brand", new), "old": ref("brand", old)}
            changed = len(moved) + con.execute(
                f"UPDATE OR IGNORE claim SET subject = :to WHERE subject = :old AND source_id IN ({cards})",
                args).rowcount
            # осталось то, что у тёзки уже есть: то же утверждение того же источника — оно и его перепроверки лишние
            con.execute(f"DELETE FROM claim_check WHERE claim_id IN (SELECT id FROM claim WHERE subject = :old "
                        f"AND source_id IN ({cards}))", args)
            changed += con.execute(f"DELETE FROM claim WHERE subject = :old AND source_id IN ({cards})", args).rowcount
            con.executemany("INSERT OR IGNORE INTO brand_category(brand_id, category_id) VALUES (?, ?)",
                            [(new, c) for c in sorted({r["category_id"] for r in moved})])
            for (category,) in con.execute("SELECT category_id FROM brand_category WHERE brand_id = ?",
                                           (old,)).fetchall():
                if section_of(category) == section and not con.execute(
                        "SELECT 1 FROM shelf_item WHERE brand_id = ? AND category_id = ?", (old, category)).fetchone():
                    changed += con.execute("DELETE FROM brand_category WHERE brand_id = ? AND category_id = ?",
                                           (old, category)).rowcount
            if changed:
                pairs.append((old, new))
    return pairs


def label_error_brands(con: sqlite3.Connection, label_errors) -> set[tuple[str, str]]:
    """Пары (производитель с этикетки, id бренда) из [magnit] label_errors. Бренд из конфига находится по brand_alias:
    запрет действует на бренд, каким бы написанием его ни назвала карточка."""
    pairs = set()
    for maker, alias in label_errors:
        row = con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ?", (alias,)).fetchone()
        if row:
            pairs.add((maker, row["brand_id"]))
    return pairs


def meta_get(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))


def save_copy(cache_dir: Path, content: bytes) -> Path:
    """Локальная копия источника; имя — sha256 содержимого."""
    sha = hashlib.sha256(content).hexdigest()
    path = cache_dir / "copies" / sha[:2] / f"{sha}.bin"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, content)  # оборванный файл под именем-хешем уже не перезаписался бы
    return path


def start_step(con: sqlite3.Connection, step: str) -> int:
    cur = con.execute("INSERT INTO step_run(step, started_at) VALUES (?, ?)", (step, clock.now_iso()))
    return int(cur.lastrowid)


def finish_step(con: sqlite3.Connection, run_id: int, status: str, message: str = "") -> None:
    con.execute("UPDATE step_run SET finished_at = ?, status = ?, message = ? WHERE id = ?",
                (clock.now_iso(), status, message, run_id))
