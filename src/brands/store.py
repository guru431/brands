"""Единственный путь записи фактов: источники, утверждения, юрлица, бренды."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from brands import clock
from brands.fsutil import write_atomic
from brands.norm import latin_lookalikes, match_key, slugify
from brands.persons import is_person_inn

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
    status: str = "active"


def ref(kind: str, ident: str) -> str:
    return f"{kind}:{ident}"


def ru_org_id(inn: str) -> str:
    inn = (inn or "").strip()
    if len(inn) != 10 or not inn.isdigit():
        raise StoreError(f"ИНН юрлица должен состоять из 10 цифр: {inn!r}")
    return f"ru:{inn}"


def _reg_key(reg_no: str) -> str:
    """Рег. номер для сравнения и для id: без пробелов, похожие кириллические и греческие буквы — латиницей."""
    return re.sub(r"\s+", "", latin_lookalikes(reg_no))


def foreign_org_id(*, country: str | None, reg_no: str | None = None, lei: str | None = None,
                   name: str | None = None) -> str:
    cc = (country or "ZZ").upper()
    if reg_no:
        return f"xx:{cc}:{_reg_key(reg_no)}"
    if lei:
        return f"lei:{lei}"
    if name and match_key(name):
        return f"nm:{cc}:{match_key(name)}"
    raise StoreError("для иностранного юрлица нужен рег. номер, LEI или название")


def add_source(con: sqlite3.Connection, *, url: str, kind: str, publisher: str, content: bytes,
               published_at: str | None = None) -> int:
    if kind not in SOURCE_KINDS:
        raise StoreError(f"неизвестный тип источника: {kind}")
    sha = hashlib.sha256(content).hexdigest()
    con.execute(
        "INSERT INTO source(url, kind, publisher, published_at, retrieved_at, content_sha256) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(url, content_sha256) DO UPDATE SET retrieved_at = excluded.retrieved_at",
        (url, kind, publisher, published_at, clock.now_iso(), sha),
    )
    row = con.execute("SELECT id FROM source WHERE url = ? AND content_sha256 = ?", (url, sha)).fetchone()
    return int(row["id"])


def add_claim(con: sqlite3.Connection, *, subject: str, relation: str, obj: str, source_id: int, method: str,
              share_exact: float | None = None, share_min: float | None = None, share_max: float | None = None,
              valid_from: str | None = None, valid_to: str | None = None, quote: str | None = None,
              confidence: float | None = None) -> int | None:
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
    if org.kind == "ru" and org.id != ru_org_id(org.inn or ""):
        raise StoreError(f"id российского юрлица должен быть ru:<ИНН>: {org.id}")
    con.execute(
        "INSERT INTO org(id, name, name_en, kind, country, country_raw, inn, ogrn, lei, reg_no, opf_code, okved, "
        "website, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
        "name_en = COALESCE(excluded.name_en, org.name_en), country = COALESCE(excluded.country, org.country), "
        "country_raw = COALESCE(excluded.country_raw, org.country_raw), ogrn = COALESCE(excluded.ogrn, org.ogrn), "
        "lei = COALESCE(excluded.lei, org.lei), reg_no = COALESCE(excluded.reg_no, org.reg_no), "
        "opf_code = COALESCE(excluded.opf_code, org.opf_code), okved = COALESCE(excluded.okved, org.okved), "
        "website = COALESCE(excluded.website, org.website), status = excluded.status, "
        "updated_at = excluded.updated_at",
        (org.id, org.name, org.name_en, org.kind, org.country, org.country_raw, org.inn, org.ogrn, org.lei,
         org.reg_no, org.opf_code, org.okved, org.website, org.status, clock.now_iso()),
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
    key = match_key(name)
    if not key:
        return None
    rows = con.execute("SELECT id, name, name_en, country FROM org WHERE kind = 'foreign'").fetchall()
    for row in rows:
        if country and row["country"] and row["country"] != country:
            continue
        if key in (match_key(row["name"]), match_key(row["name_en"] or "")):
            return row["id"]
    return None


def upsert_brand(con: sqlite3.Connection, name: str, category_id: str) -> str:
    key = match_key(name)
    if not key:
        raise StoreError(f"пустое название бренда: {name!r}")
    row = con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ?", (key,)).fetchone()
    if row:
        brand_id = row["brand_id"]
    else:
        base = slugify(name)
        brand_id = base
        if con.execute("SELECT 1 FROM brand WHERE id = ?", (brand_id,)).fetchone():
            base = brand_id = f"{base}-{category_id}"
        n = 2
        while con.execute("SELECT 1 FROM brand WHERE id = ?", (brand_id,)).fetchone():
            brand_id, n = f"{base}-{n}", n + 1
        con.execute("INSERT INTO brand(id, name, norm, created_at) VALUES (?, ?, ?, ?)",
                    (brand_id, name.strip(), key, clock.now_iso()))
        con.execute("INSERT INTO brand_alias(alias_norm, brand_id) VALUES (?, ?)", (key, brand_id))
    con.execute("INSERT OR IGNORE INTO brand_category(brand_id, category_id) VALUES (?, ?)", (brand_id, category_id))
    return brand_id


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
