"""Шаг declarations (месячный цикл): выпуски реестра деклараций Росаккредитации → зеркало, затем сверка пар «бренд +
производитель с этикетки» с юрлицами деклараций бренда (спецификация 2026-10-21-brands-declarations)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from collections import defaultdict
from dataclasses import dataclass

from brands import clock, makers, store
from brands.db import tx
from brands.http import FetchError, remove_legacy_downloads, temporary_download
from brands.norm import ascii_key, ascii_words, inn_ok, match_key, org_match
from brands.persons import is_individual, mask_person_inns
from brands.sources import fsa

OUTCOMES = ("confirmed", "replaced", "removed", "new", "new_section", "foreign", "none")
MIN_KEY = 3  # ключ бренда короче ищется в тексте деклараций повсюду
MAX_WORDS = 4  # бренд в тексте — склейка до стольких подряд идущих слов («L'Oréal Paris» — три)
STRICT = ("exact", "skeleton")
_CHUNK = 900

# Товарная область декларации по коду — разделы верхнего уровня полки ([categories] конфига), где такой товар бывает.
# Репетиция 2026-10-21: тёзки с этикетки из чужой области (печенье «Полет» и детектор «Полет», сушки «Бостон+» и швейное
# ООО «Бостон») давали ложные звенья и замены. Код вне таблиц — ни одного раздела; кода нет — область неизвестна.
FOOD = frozenset({"drinks", "dairy", "snacks", "sweets"})
HOUSEHOLD, HYGIENE, BOTH = frozenset({"household"}), frozenset({"hygiene"}), frozenset({"household", "hygiene"})
# ТН ВЭД: группа 1–24 — еда; дальше — по товарной позиции (4 знака), затем по группе (2 знака).
_TNVED = {"3307": BOTH, "3401": BOTH, "3808": HOUSEHOLD, "8212": HYGIENE, "8510": HYGIENE, "9619": HYGIENE,
          "30": HYGIENE, "33": HYGIENE, "34": HOUSEHOLD, "39": BOTH, "40": BOTH, "44": HOUSEHOLD, "48": BOTH, "56": BOTH,
          "63": HOUSEHOLD, "73": HOUSEHOLD, "76": HOUSEHOLD, "82": HOUSEHOLD, "96": BOTH}
# ОКПД2 (с точками): по подклассу, затем по разделу.
_OKPD2 = {"20.41": BOTH, "20.42": HYGIENE, "01": FOOD, "03": FOOD, "10": FOOD, "11": FOOD, "13": HOUSEHOLD,
          "17": BOTH, "20": HOUSEHOLD, "21": HYGIENE, "22": BOTH, "32": BOTH}


def sections_of(codes: str | None) -> frozenset[str] | None:
    """Разделы полки, к которым относятся коды декларации (объединение по всем кодам); кодов нет — None."""
    if not codes:
        return None
    found: set[str] = set()
    for code in codes.split(";"):
        code = code.strip()
        if not fsa.CODE_RE.fullmatch(code):
            continue
        if "." in code:
            found |= _OKPD2.get(code[:5], _OKPD2.get(code[:2], frozenset()))
            continue
        code = code.zfill(len(code) + len(code) % 2)  # ТН ВЭД без ведущего нуля: «401201109» — это 0401201109
        if 1 <= int(code[:2]) <= 24:
            found |= FOOD
        else:
            found |= _TNVED.get(code[:4], _TNVED.get(code[:2], frozenset()))
    return frozenset(found)


@dataclass(frozen=True)
class Candidate:
    """Юрлицо из деклараций бренда одной товарной области: самая свежая из них (reg_date, номер, выпуск)."""
    inn: str
    name: str
    reg_date: str
    number: str
    archive: str
    sections: frozenset[str] | None  # sections_of кодов декларации; None — область неизвестна
    roles: tuple[str, ...]
    numbers: tuple[str, ...]  # для отчёта о других основаниях, выбор звена по-прежнему по свежей декларации

    def fits(self, sections: set[str]) -> bool:
        """Декларация может относиться к товарам этих разделов полки: область та же или неизвестна."""
        return self.sections is None or bool(self.sections & sections)


def update(con: sqlite3.Connection, dcon: sqlite3.Connection, http, settings) -> dict:
    """Выпуски, которых ещё нет в зеркале (кроме тех, чьи данные уже загружены из другого, — fsa.superseded).
    Оборванный или нечитаемый выпуск пропускается до следующего запуска и считается в errors; архив удаляется сразу
    после чтения — в нём ФИО предпринимателей. Сменившийся формат (fsa.FormatError) роняет шаг."""
    fsa.require_7z()
    remove_legacy_downloads(settings.cache_dir / "fsa", "data-*.7z*")
    passport = http.get(fsa.PASSPORT_URL)
    if passport.status != 200:
        raise FetchError(f"паспорт набора деклараций: HTTP {passport.status}")
    counts = {"archives_new": 0, "archives_superseded": 0, "errors": 0, "periods_loaded": 0, "rows": 0}
    loaded = fsa.loaded_archives(dcon)
    # новые первыми: тогда и в пустом зеркале выпуск с той же датой данных и более старой структурой уже не нужен
    archives = fsa.archive_names(passport.text())
    if not archives:
        raise fsa.FormatError("в паспорте деклараций нет ссылок на выпуски")
    for name in reversed(archives):
        if name in loaded:
            continue
        if fsa.superseded(name, loaded):
            counts["archives_superseded"] += 1
            continue
        try:
            with temporary_download(http, fsa.PASSPORT_URL + name, name) as path:
                newest: dict[str, fsa.Member] = {}  # ноябрь 2022 лежит в архиве дважды
                for m in fsa.members(path):
                    if m.period not in newest or m.modified > newest[m.period].modified:
                        newest[m.period] = m
                if not newest:
                    raise fsa.FormatError(f"{name}: нет CSV с периодами регистрации")
                for m in sorted(newest.values(), key=lambda m: m.period):
                    with fsa.open_member(path, m.name) as fh:
                        written = fsa.load_member(dcon, name, m, fsa.parse_rows(fh, include_revoked=True))
                    counts["periods_loaded"] += bool(written)
                    counts["rows"] += written
        except (FetchError, subprocess.CalledProcessError, RuntimeError, fsa.CsvRecordError):
            counts["errors"] += 1
            continue
        _sources(con, {name})
        fsa.add_archive(dcon, name)
        loaded.add(name)
        counts["archives_new"] += 1
    return counts


def _sources(con: sqlite3.Connection, names: set[str]) -> dict[str, int]:
    """Выпуск → источник основной базы, найденный по самому выпуску (адрес набора и sha256 имени); источника нет —
    заводится. retrieved_at найденного не сдвигается: по нему resolve и перепроверка судят о свежести источника."""
    by_sha = {hashlib.sha256(name.encode()).hexdigest(): name for name in names}
    found = {by_sha[sha]: sid for sid, sha in con.execute(
        "SELECT id, content_sha256 FROM source WHERE url = ?", (fsa.PASSPORT_URL,)) if sha in by_sha}
    with tx(con):
        for name in sorted(names - found.keys()):
            found[name] = store.add_source(con, url=fsa.PASSPORT_URL, kind="registry", publisher=fsa.PUBLISHER,
                                           content=name.encode(), published_at=fsa.archive_date(name))
        con.executemany("INSERT OR IGNORE INTO declaration_release(source_id, archive) VALUES (?, ?)",
                        [(sid, name) for name, sid in found.items()])
    return found


def _candidates(dcon: sqlite3.Connection, keys: set[str], revoked: set[str] = frozenset()) -> dict[str, list[Candidate]]:
    """Один проход по зеркалу: ключ бренда → юрлица деклараций, где ключ совпал со склейкой 1–MAX_WORDS подряд
    идущих слов текста. Склейка обрывается, как только она уже не начало ни одного ключа. Номер с неверной
    контрольной цифрой — не ИНН (опечатка реестра или зарубежный налоговый номер): юрлицо считается зарубежным."""
    prefixes = {k[:i] for k in keys for i in range(1, len(k) + 1)}
    archive_of = dict(dcon.execute("SELECT period, archive FROM decl_file").fetchall())
    # (ключ, decl_org.id, товарная область) → самая свежая декларация
    numbers = defaultdict(set)
    best: dict[tuple[str, int, frozenset[str] | None], tuple[str, str, str, tuple[str, ...]]] = {}
    for text, maker_id, applicant_id, reg_date, number, period, codes in dcon.execute(
            "SELECT text, maker_id, applicant_id, reg_date, number, period, codes FROM decl"):
        if number in revoked or mask_person_inns(number) != number or is_individual(number):
            continue
        found = set()
        for field in text.split(" ; "):
            words = ascii_words(field)
            for i in range(len(words)):
                joined = ""
                for word in words[i:i + MAX_WORDS]:
                    joined += word
                    if joined not in prefixes:
                        break
                    if joined in keys:
                        found.add(joined)
        if not found:
            continue
        decl, area = (reg_date or "", number, archive_of[period]), sections_of(codes)
        for key in found:
            for org in {maker_id, applicant_id}:
                if org is None:
                    continue
                numbers[key, org, area].add(number)
                if decl[:2] > best.get((key, org, area), ("", ""))[:2]:
                    roles = tuple(role for oid, role in ((maker_id, "изготовитель"), (applicant_id, "заявитель"))
                                  if org == oid)
                    best[(key, org, area)] = (*decl, roles)
    ids = sorted({org for _, org, _ in best})
    orgs = {}
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start:start + _CHUNK]
        marks = ", ".join("?" * len(chunk))
        orgs.update((r[0], (r[1] if inn_ok(r[1]) else "", r[2])) for r in dcon.execute(
            f"SELECT id, inn, name FROM decl_org WHERE id IN ({marks})", chunk))
    out: dict[str, list[Candidate]] = defaultdict(list)
    for (key, org, area), (reg_date, number, archive, roles) in best.items():
        out[key].append(Candidate(*orgs[org], reg_date, number, archive, area, roles,
                                  tuple(sorted(numbers[key, org, area]))))
    return out


def _freshest(cands) -> Candidate | None:
    return max(cands, key=lambda c: (c.reg_date, c.number, c.archive, c.name, c.roles), default=None)


def _pairs(con: sqlite3.Connection, settings) -> dict[tuple[str, str], tuple[set[str], set[str], bool]]:
    from brands.resolve import shelf_cutoff

    result = {}
    rows = con.execute(
        "WITH fresh AS (SELECT DISTINCT brand_id FROM shelf_item WHERE observed_at >= :cutoff) "
        "SELECT s.brand_id, s.manufacturer_norm, b.name, s.brand_raw, s.category_id, f.brand_id IS NOT NULL "
        "FROM shelf_item s JOIN brand b ON b.id = s.brand_id LEFT JOIN fresh f ON f.brand_id = s.brand_id "
        "WHERE COALESCE(s.manufacturer_norm, '') != '' AND (s.observed_at >= :cutoff OR f.brand_id IS NULL)",
        {"cutoff": shelf_cutoff(con)})
    for brand, norm, name, raw, category, fresh in rows:
        keys, sections, _ = result.setdefault((brand, norm), (set(), set(), bool(fresh)))
        keys.update(key for word in (name, raw) if len(key := ascii_key(word)) >= MIN_KEY)
        sections.add(settings.section_of(category))
    for alias, name in settings.brand_variants.items():
        ids = {r[0] for r in con.execute("SELECT brand_id FROM brand_alias WHERE alias_norm = ? OR alias_norm LIKE ?",
                                        (match_key(name), match_key(name) + "@%"))}
        for (brand, _), (keys, _, _) in result.items():
            if brand in ids and len(alias) >= MIN_KEY:
                keys.add(alias)
    return result


def explain(con: sqlite3.Connection, dcon: sqlite3.Connection, settings, brand_id: str, norm: str) -> dict:
    pair = (brand_id, norm)
    keys, sections, _ = _pairs(con, settings).get(pair, (set(), set(), False))
    if not sections:
        return {"reason": "пары нет на полке"}
    if (norm, brand_id) in store.label_error_brands(con, settings.label_errors):
        return {"reason": "этикетка исключена настройкой label_errors"}
    stored = con.execute("SELECT outcome, rejected, inn, decl_no, source_id "
                         "FROM maker_check WHERE brand_id = ? AND name_norm = ?", pair).fetchone()
    transfer = con.execute("SELECT t.origin, t.section, t.decl_no, t.roles, s.url FROM declaration_transfer t "
                           "JOIN source s ON s.id = t.source_id WHERE t.brand_id = ? AND t.name_norm = ?", pair).fetchone()
    if transfer:
        return {"reason": "косвенное подтверждение по этикетке другой марки", "label": norm,
                "transfer": {**dict(transfer), "roles": json.loads(transfer["roles"])}, "last_outcome": dict(stored),
                "direct_reason": "ключ марки слишком короткий" if not keys else "нет прямого подтверждения"}
    if not keys:
        return {"reason": "ключ марки слишком короткий"}
    found = _candidates(dcon, keys, {r[0] for r in dcon.execute("SELECT number FROM decl_revoked")})
    hits = {c for key in keys for c in found.get(key, ())}
    area = [c for c in hits if c.fits(sections)]
    named = [c for c in area if org_match(norm, c.name) in STRICT]
    inns = {c.inn for c in named if c.inn}
    reason = ("несколько подходящих ИНН" if len(inns) > 1 else "совпало юрлицо"
              if named else "название изготовителя не совпало" if area else "нет декларации марки в нужной области"
              if hits else "марка не найдена в зеркале")
    roles = []
    if stored and stored["decl_no"]:
        roles = [r[0] for r in con.execute("SELECT role FROM declaration_role WHERE brand_id = ? AND name_norm = ? "
                                          "AND number = ? AND source_id = ? ORDER BY role",
                                          (*pair, stored["decl_no"], stored["source_id"]))]
    return {"reason": reason, "sections": sorted(sections), "brand_matches": len(hits), "area_matches": len(area),
            "name_matches": len(named), "inns": sorted(inns), "declarations": sorted({c.number for c in named}),
            "last_outcome": {**dict(stored), "roles": roles} if stored else None}


def check(con: sqlite3.Connection, dcon: sqlite3.Connection, settings, *, complete: bool = True) -> dict:
    """Сверка всех пар «бренд + производитель с этикетки» (строки полки с непустым производителем) со всеми
    декларациями зеркала — исход пары в maker_check (спецификация, разделы 4–5). Прежняя пара — название разрешено
    в manufacturer_name, и утверждение «бренд → производитель → это юрлицо» уже есть: строгое противоречие её
    исправляет, а без него она остаётся. Новая пара получает юрлицо, только если реестр называет его строго и одно.
    complete=False — в этом запуске не загрузился выпуск: прежний ИНН мог остаться в нём, противоречие не выносится."""
    pairs = _pairs(con, settings)
    if not complete:
        return {"pairs": len(pairs), "deferred": len(pairs), **dict.fromkeys(OUTCOMES, 0)}
    resolved = dict(con.execute("SELECT name_norm, org_id FROM manufacturer_name WHERE status = 'resolved'").fetchall())
    with tx(con):
        con.execute("INSERT OR IGNORE INTO manufacturer_inferred SELECT c.id FROM maker_check k "
                    "JOIN shelf_item i ON i.brand_id = k.brand_id AND i.manufacturer_norm = k.name_norm "
                    "JOIN claim c ON c.subject = 'brand:' || k.brand_id AND c.object = 'org:' || k.org_id "
                    "AND c.source_id = i.source_id AND c.relation = 'manufacturer' WHERE k.outcome = 'new_section'")
    claimed = makers.legacy_links(con)
    # прошлая сверка: звено, которое поставил сам реестр (юрлицо заведено, утверждение стоит), — тоже прежнее
    previous = {(r[0], r[1]): tuple(r[2:]) for r in con.execute(
        "SELECT brand_id, name_norm, outcome, inn, foreign_name, decl_no, source_id, org_id FROM maker_check")}
    sources = _sources(con, fsa.loaded_archives(dcon) | {r[0] for r in dcon.execute("SELECT DISTINCT archive FROM decl_file")})
    banned = store.label_error_brands(con, settings.label_errors)
    revoked = {r[0] for r in dcon.execute("SELECT number FROM decl_revoked")}
    cands = _candidates(dcon, set().union(*(keys for keys, _, _ in pairs.values())), revoked)
    corroborated = defaultdict(list)
    selected = {}
    transfers = []
    support = set()

    def outcome(name: str, inn: str | None = None, decl: Candidate | None = None, *, foreign: str | None = None,
                prior: str | None = None) -> tuple:
        return (name, inn, foreign, decl.number if decl else None, sources.get(decl.archive) if decl else None, prior)

    def direct(pair, name, inn, candidates, prior=None):
        _, sections, fresh = pairs[pair]
        strict_matches = [c for c in candidates if c.inn == inn and org_match(pair[1], c.name) in STRICT]
        decl = _freshest(strict_matches) or _freshest(c for c in candidates if c.inn == inn)
        if fresh:
            for candidate in strict_matches:
                available = sections if candidate.sections is None else sections & candidate.sections
                for section in available:
                    corroborated[(pair[1], section)].append((pair[0], candidate))
        support.update((*pair, pair[0], doc) for c in candidates if c.inn == inn for doc in c.numbers)
        selected[pair] = decl
        return outcome(name, inn, decl, prior=prior)

    results: dict[tuple[str, str], tuple] = {}  # пара → (исход, inn, foreign_name, decl_no, source_id, прежнее юрлицо)
    open_pairs = []  # новые пары без строгих ИНН: new_section решается, когда известны исходы остальных пар названия
    for (brand_id, norm), (keys, sections, _) in pairs.items():
        pair = brand_id, norm
        if (norm, brand_id) in banned:  # ошибка карточки ([magnit] label_errors): ни звена, ни исхода для соседей пары
            results[(brand_id, norm)] = outcome("none")
            continue
        # только декларации той же товарной области, что товары пары на полке (или без кодов)
        mine = {c for key in keys for c in cands.get(key, ()) if c.fits(sections)}
        kinds = [(c, org_match(norm, c.name)) for c in mine]
        strict = {c.inn for c, kind in kinds if kind in STRICT and c.inn}
        # опровергнуть прежнее звено может только декларация с кодом той же области: без кода тёзка мог декларировать
        # совсем другой товар (стиральный порошок «Аванта» против зубного порошка, выпуск 2022 года без кодов)
        rivals = {c.inn for c, kind in kinds if kind in STRICT and c.inn and c.sections is not None}
        # ИНН любой декларации бренда — и под другим названием: прежнее юрлицо, которое декларирует бренд, не опровергнуто
        by_inn = {inn: _freshest(c for c in mine if c.inn == inn) for inn in {c.inn for c in mine if c.inn}}
        old = previous.get((brand_id, norm))
        # звено реестра с декларацией самой пары без противоречия остаётся, как было; new_section держится на соседях
        # и пересчитывается каждый раз — соседа сняли (противоречие, label_errors), уходит и оно
        if (old and old[3] not in revoked and old[0] in makers.OWN_ORG and old[0] != "new_section"
                and old[5] and (brand_id, old[5]) in claimed):
            prior, kept = old[5], (*old[:5], None)
        else:
            prior = resolved.get(norm)
            prior, kept = (prior, outcome("none")) if prior and (brand_id, prior) in claimed else (None, None)
        if prior:
            inn = prior.removeprefix("ru:") if prior.startswith("ru:") else None
            if inn is None:  # зарубежное юрлицо: реестр называет его российскую «дочку», группа та же
                results[(brand_id, norm)] = kept
            elif inn in by_inn:
                results[pair] = direct(pair, "confirmed", inn, mine, prior)
            elif len(rivals) == 1:
                (new,) = rivals
                results[pair] = direct(pair, "replaced", new, mine)
            else:
                results[(brand_id, norm)] = outcome("removed") if rivals else kept
        elif len(strict) == 1:
            (new,) = strict
            results[pair] = direct(pair, "new", new, mine)
        elif strict:  # тёзки
            results[(brand_id, norm)] = outcome("none")
        else:
            open_pairs.append(((brand_id, norm), _freshest(c for c, kind in kinds if kind in STRICT and not c.inn)))
    for (brand_id, norm), foreign in open_pairs:
        sections = pairs[(brand_id, norm)][1]
        origins = [(section, org, c) for section in sections for org, c in corroborated[(norm, section)]]
        inns = {c.inn for _, _, c in origins}
        if len(inns) == 1:
            section, org, declaration = max(origins, key=lambda x: (x[2].reg_date, x[2].number, x[0], x[1]))
            results[(brand_id, norm)] = outcome("new_section", declaration.inn)
            support.update((brand_id, norm, origin, doc) for _, origin, c in origins for doc in c.numbers)
            transfers.append((brand_id, norm, org, section, declaration.number, sources[declaration.archive],
                              json.dumps(declaration.roles)))
        elif foreign is not None:
            results[(brand_id, norm)] = outcome("foreign", None, foreign, foreign=foreign.name)
            selected[(brand_id, norm)] = foreign
        else:
            results[(brand_id, norm)] = outcome("none")
    with tx(con):
        _save(con, results)
        if revoked:
            rows = con.execute(
                "SELECT c.id, c.quote, (SELECT k.result FROM claim_check k WHERE k.claim_id = c.id "
                "AND k.checked_at >= s.retrieved_at ORDER BY k.id DESC LIMIT 1) "
                "FROM claim c JOIN source s ON s.id = c.source_id WHERE s.publisher = ? AND c.quote IS NOT NULL",
                (fsa.PUBLISHER,))
            changed = [cid for cid, number, last in rows if number in revoked and last != "refuted"]
            now = clock.now_iso()
            con.executemany("INSERT INTO claim_check(claim_id, checked_at, result, detail) "
                            "VALUES (?, ?, 'refuted', 'декларация недействительна')", ((cid, now) for cid in changed))
        con.execute("DELETE FROM declaration_support")
        con.executemany("INSERT INTO declaration_support VALUES (?, ?, ?, ?)", sorted(support))
        con.execute("DELETE FROM declaration_transfer")
        con.executemany("INSERT INTO declaration_transfer VALUES (?, ?, ?, ?, ?, ?, ?)", transfers)
        con.execute("DELETE FROM declaration_role AS d WHERE NOT EXISTS (SELECT 1 FROM maker_check m "
                    "WHERE m.brand_id = d.brand_id AND m.name_norm = d.name_norm AND m.decl_no = d.number "
                    "AND m.source_id = d.source_id)")
        con.execute("DELETE FROM declaration_match")
        for (brand, norm), candidate in selected.items():
            match = org_match(norm, candidate.name)
            if match in STRICT:
                con.execute("INSERT INTO declaration_match VALUES (?, ?, ?)", (brand, norm, match))
            con.executemany("INSERT OR IGNORE INTO declaration_role VALUES (?, ?, ?, ?, ?)",
                            [(brand, norm, candidate.number, sources[candidate.archive], role)
                             for role in candidate.roles])
    counts = dict.fromkeys(OUTCOMES, 0)
    for r in results.values():
        counts[r[0]] += 1
    return {"pairs": len(results), **counts}


def _save(con: sqlite3.Connection, results: dict[tuple[str, str], tuple]) -> None:
    """Исходы — вместо прежних; пар, которых больше нет на полке, не остаётся. Юрлицо, заведённое manufacturers, и
    отказ сохраняются, пока реестр называет у пары то же юрлицо; у confirmed юрлицо — прежнее."""
    kept = {(r[0], r[1]): tuple(r[2:]) for r in con.execute(
        "SELECT brand_id, name_norm, inn, foreign_name, org_id, rejected, rejected_at FROM maker_check")}
    now = clock.now_iso()
    with tx(con):
        con.executemany("DELETE FROM maker_check WHERE brand_id = ? AND name_norm = ?", kept.keys() - results.keys())
        for (brand_id, norm), (name, inn, foreign_name, decl_no, source_id, prior) in results.items():
            old = kept.get((brand_id, norm))
            org_id, rejected, rejected_at = old[2:] if old and old[:2] == (inn, foreign_name) else (None, None, None)
            con.execute(
                "INSERT OR REPLACE INTO maker_check(brand_id, name_norm, outcome, inn, foreign_name, decl_no, source_id, "
                "org_id, rejected, rejected_at, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (brand_id, norm, name, inn, foreign_name, decl_no, source_id, prior or org_id, rejected, rejected_at,
                 now))


def review(con: sqlite3.Connection, limit: int, *, number: str | None = None,
           origin: tuple[str, str] | None = None) -> dict:
    from brands.resolve import shelf_cutoff

    cutoff = shelf_cutoff(con)
    counts = dict(con.execute("SELECT brand_id || '|' || manufacturer_norm, COUNT(*) FROM shelf_item "
                              "WHERE observed_at >= ? AND manufacturer_norm IS NOT NULL GROUP BY 1", (cutoff,)))
    if number or origin:
        bases = defaultdict(set)
        for brand, label, source, doc in con.execute(
                "SELECT brand_id, name_norm, origin, number FROM declaration_support UNION "
                "SELECT brand_id, name_norm, origin, decl_no FROM declaration_transfer UNION "
                "SELECT brand_id, name_norm, brand_id, decl_no FROM maker_check WHERE decl_no IS NOT NULL"):
            bases[brand, label].add((source, doc))
        dependencies = []
        for (brand, label), entries in bases.items():
            selected = {(src, doc) for src, doc in entries if (not number or doc == number)
                        and (not origin or origin == (src, label))}
            if selected:
                dependencies.append({"brand": brand, "maker": label, "items": counts.get(f"{brand}|{label}", 0),
                                     "direct": any(src == brand for src, _ in selected),
                                     "matches": sorted(selected), "alternatives": sorted(entries - selected)})
        dependencies.sort(key=lambda x: (-x["items"], x["brand"], x["maker"]))
        return {"dependencies": dependencies}
    rows = con.execute("SELECT k.brand_id, k.name_norm, k.outcome, k.inn, k.decl_no, t.origin, "
                       "t.decl_no AS transfer_no, s.url, r.role, d.kind "
                       "FROM maker_check k LEFT JOIN declaration_transfer t USING(brand_id, name_norm) "
                       "LEFT JOIN declaration_role r ON r.brand_id = k.brand_id AND r.name_norm = k.name_norm "
                       "AND r.number = k.decl_no AND r.source_id = k.source_id "
                       "LEFT JOIN declaration_match d ON d.brand_id = k.brand_id AND d.name_norm = k.name_norm "
                       "LEFT JOIN source s ON s.id = COALESCE(t.source_id, k.source_id) "
                       "WHERE k.outcome IN ('confirmed', 'replaced', 'new', 'new_section')")
    groups = defaultdict(dict)
    for row in rows:
        key = f"{row['brand_id']}|{row['name_norm']}"
        bases = []
        if row["origin"]:
            bases.append("соседняя марка")
        if row["role"] == "заявитель":
            bases.append("заявитель")
        if row["kind"] == "skeleton":
            bases.append("фонетическое совпадение")
        for basis in bases:
            groups[basis][key] = {"brand": row["brand_id"], "maker": row["name_norm"], "inn": row["inn"],
                                  "items": counts.get(key, 0), "source": row["url"],
                                  "declaration": row["transfer_no"] or row["decl_no"], "origin": row["origin"]}
    return {reason: {"brands": len({x["brand"] for x in group.values()}),
                     "items": sum(x["items"] for x in group.values()),
                     "sample": sorted(group.values(), key=lambda x: (-x["items"], x["brand"], x["maker"]))[:limit]}
            for reason, group in sorted(groups.items())}


def run(con: sqlite3.Connection, http, settings) -> dict:
    """Новые выпуски в зеркало, затем сверка всех пар по всему зеркалу."""
    dcon = fsa.connect(settings.declarations_path)
    try:
        counts = update(con, dcon, http, settings)
        return {**counts, **check(con, dcon, settings, complete=not counts["errors"])}
    finally:
        dcon.close()
