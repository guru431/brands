"""Шаг 2. Производитель с этикетки → юрлицо с ИНН: поиск в ЕГРЮЛ, точное совпадение или выбор LLM из кандидатов.
Подсказка LLM, допустимые ОКВЭД и сокращения этикеток — из профилей разделов полки ([profiles] в конфиге)."""
from __future__ import annotations

import dataclasses
import re
import sqlite3
from collections.abc import Collection, Mapping, Sequence

from brands import clock, makers, store
from brands.config import Profile
from brands.db import tx
from brands.http import FetchError
from brands.llm import choose_candidate
from brands.norm import org_forms, org_query
from brands.sources.egrul import EgrulError, EgrulLimit, OrgCandidate
from brands.sources.gleif import LeiRecord, is_person, latin_name, name_key
from brands.steps import foreign, owners

FOREIGN_CONTEXT = ("Зарубежный производитель с этикетки товара в «Магните» (разделы: {sections}); в ЕГРЮЛ не найден. "
                   "Бренды этого производителя на полке: {brands}.")
_LATIN = re.compile(r"[A-Za-z]")
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
# LEI действует: выдан или переводится к другому оператору (перевод на действие кода не влияет).
VALID_LEI = ("ISSUED", "PENDING_TRANSFER", "PENDING_ARCHIVAL")
RETRY_DAYS = 30
# Доля лимита ЕГРЮЛ за запуск, которую шаг может потратить: остаток — шагу owners, он идёт следом в том же цикле.
# Без остатка владельцы новых изготовителей ищутся лишь следующими ночами, и цепочки, достроенные позже, сдвигают
# верхних владельцев уже опубликованных брендов — предохранитель (сборки 20–21).
LIMIT_SHARE = 2 / 3
MAX_CANDIDATES = 10
# Поиск ЕГРЮЛ ОКВЭД не отдаёт: его берём из выписки, но только у лучших кандидатов — каждая выписка ~6 запросов.
OKVED_CANDIDATES = 3
MIN_QUERY = 4  # по трём буквам поиск ЕГРЮЛ даёт сотни случайных юрлиц
_ZMV = re.compile(r"\bзавод минеральных вод\b")
_LAT2CYR = (("shch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ya", "я"), ("yu", "ю"),
            *zip("abcdefghijklmnopqrstuvwxyz", "а б к д е ф г х и ж к л м н о п к р с т у в в кс и з".split()))


def search_query(raw: str) -> str:
    """Запрос к поиску ЕГРЮЛ. Латинское название — транслитом кириллицей: в ЕГРЮЛ наименования на русском
    («IDS Borjomi» → «идс боржоми» находит ООО «ИДС БОРЖОМИ»)."""
    query = org_query(raw)
    if re.search(r"[a-z]", query) and not re.search(r"[а-я]", query):
        for lat, cyr in _LAT2CYR:
            query = query.replace(lat, cyr)
    return query


def search_queries(raw: str, profiles: Sequence[Profile], common: Mapping[str, str]) -> list[str]:
    """Запросы к поиску по очереди: сырой и по одному на профиль раздела с раскрытыми сокращениями этикетки
    («Балтика ПК» → «балтика пивоваренная компания»); словарь профиля дополняет общий и перекрывает его. Название
    целиком из сокращений («МК») не раскрывается: голое «молочный комбинат» — не название, а единственное такое
    юрлицо с подходящим ОКВЭД принялось бы без LLM; целые названия-сокращения («МПК») — из full_names профиля.
    Повторы и запросы короче MIN_QUERY отбрасываются."""
    query = search_query(raw)
    words = query.split()
    expanded = []
    for p in profiles:
        table = {**common, **p.abbreviations}
        if query in p.full_names:
            expanded.append(p.full_names[query])
        elif any(w not in table for w in words):
            expanded.append(" ".join(table.get(w, w) for w in words))
    return [q for q in dict.fromkeys((query, *expanded)) if len(q) >= MIN_QUERY]


def name_profiles(con: sqlite3.Connection, settings, name_norm: str) -> tuple[list[Profile], bool]:
    """Профили разделов, где на полке есть карточки этого производителя, в порядке settings.profiles, и признак, что
    такие карточки есть. Категория, которой уже нет в конфиге, не учитывается; карточек нет — все профили (для
    подсказки LLM и раскрытия сокращений) и False: раздел названия неизвестен."""
    tops = set()
    for (category_id,) in con.execute("SELECT DISTINCT category_id FROM shelf_item WHERE manufacturer_norm = ?",
                                      (name_norm,)):
        category = settings.categories.get(category_id)
        if category is not None:
            tops.add(category.parent or category.id)
    own = [p for key, p in settings.profiles.items() if key in tops]
    return (own, True) if own else (list(settings.profiles.values()), False)


def _words(name: str) -> frozenset[str]:
    """Слова названия без ОПФ; «завод минеральных вод» и «ЗМВ» — одно и то же."""
    return frozenset(re.findall(r"\w+", _ZMV.sub("змв", org_query(name))))


def _similarity(query: frozenset[str], c: OrgCandidate) -> float:
    """Доля общих слов (Жаккар) с кратким или полным наименованием — что ближе."""
    return max((len(query & w) / len(query | w) for w in (_words(c.name_short), _words(c.name_full)) if w), default=0.0)


def _with_okved(egrul, c: OrgCandidate) -> OrgCandidate:
    try:
        card, _ = egrul.company(c.inn)
    except EgrulLimit:
        raise
    except EgrulError:  # выписка одного юрлица не получилась — кандидат остаётся, только без ОКВЭД
        return c
    return dataclasses.replace(c, okved=card.okved)


def _describe(c: OrgCandidate) -> str:
    state = "действует" if c.active else "ликвидирована"
    return f"{c.name_full or c.name_short} | ИНН {c.inn} | ОКВЭД {c.okved or '-'} | регион {c.region or '-'} | {state}"


def resolve_name(egrul, llm, raw: str, min_conf: float, retailer_inns: Collection[str], profiles: Sequence[Profile],
                 common: Mapping[str, str], *, on_shelf: bool = True) -> tuple[OrgCandidate | None, float, str, bool]:
    """profiles — разделы полки этого названия (name_profiles): точное совпадение без LLM принимается, если ОКВЭД
    начинается с префикса любого из них; подсказка LLM — их подсказки, по строке на раздел. on_shelf=False — карточек
    полки у названия нет и profiles — все разделы сразу: их ОКВЭД вместе ничего не отсекают, точное совпадение
    (кроме самой сети) без LLM не принимается.
    Последнее в ответе — нашлись ли в ЕГРЮЛ действующие юрлица с точно таким названием: тогда название российское,
    даже если выбрать из них не удалось («Ascania» — десятки ООО «АСКАНИЯ»), и в GLEIF его не ищут.
    Юрлицо, которое прежний запрос показал среди нескольких точных совпадений, не принимается без LLM и тогда, когда
    другой запрос видит его одного: страница выдачи — 20 строк, тёзка остался за ней («Трейд-Юг ТД», сборка 21)."""
    plausible = tuple(prefix for p in profiles for prefix in p.okved)
    word_sets: list[frozenset[str]] = []
    pool: dict[str, OrgCandidate] = {}  # действующие кандидаты всех запросов по ИНН, в порядке выдачи ЕГРЮЛ
    checked: set[str] = set()
    ambiguous: set[str] = set()  # ИНН точных совпадений запросов, где их было несколько
    namesakes = False
    for query in search_queries(raw, profiles, common):
        words = _words(query)
        word_sets.append(words)
        candidates, _ = egrul.search(query)
        active = [c for c in candidates if c.active]
        for c in active:
            pool.setdefault(c.inn, c)
        exact = [c for c in active if words in (_words(c.name_short), _words(c.name_full))]
        namesakes = namesakes or bool(exact)
        # изготовитель собственной марки — сама сеть («Тандер»): из одноимённых берём её, ОКВЭД торговли тут не довод
        exact = [c for c in exact if c.inn in retailer_inns] or exact
        if len(exact) > 1:
            ambiguous.update(c.inn for c in exact)
        if len(exact) != 1 or exact[0].inn in ambiguous:
            continue
        found = exact[0]
        if found.inn in retailer_inns:
            return found, 1.0, "parser", True
        # сбой выписки (EgrulError) не принимает юрлицо вслепую: run пометит название и повторит через RETRY_DAYS
        card, _ = egrul.company(found.inn)
        found = pool[found.inn] = dataclasses.replace(found, okved=card.okved)
        checked.add(found.inn)
        if on_shelf and (found.okved is None or found.okved.startswith(plausible)):
            return found, 1.0, "parser", True
        # название совпало, а деятельность чужая («Айсберг» — прокат техники): следующий запрос, затем LLM с ОКВЭД
    if not pool or llm is None:
        return None, 0.0, "parser", namesakes
    # лучшие — с наибольшей долей общих слов с любым из запросов; при равенстве — порядок выдачи ЕГРЮЛ
    active = sorted(pool.values(), key=lambda c: -max(_similarity(w, c) for w in word_sets))[:MAX_CANDIDATES]
    active[:OKVED_CANDIDATES] = [c if c.inn in checked else _with_okved(egrul, c) for c in active[:OKVED_CANDIDATES]]
    index, confidence = choose_candidate(llm, query=raw, context="\n".join(p.context for p in profiles),
                                         candidates=[_describe(c) for c in active])
    if index is None or confidence < min_conf:
        return None, confidence, "llm", namesakes
    return active[index], confidence, "llm", namesakes


def has_latin(raw: str) -> bool:
    """В GLEIF идут только названия с латиницей: кириллическое («Меркурий») совпало бы с фирмами СНГ."""
    return bool(_LATIN.search(raw))


def shelf_brands(con: sqlite3.Connection, name_norm: str, limit: int = 10) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT DISTINCT b.name FROM shelf_item s JOIN brand b ON b.id = s.brand_id WHERE s.manufacturer_norm = ? "
        "ORDER BY b.name LIMIT ?", (name_norm, limit))]


def gleif_candidates(gleif, raw: str) -> list[LeiRecord]:
    """Записи GLEIF, у которых одно из названий без юридической формы совпало с этикеткой; только действующие юрлица.
    Действующий LEI предпочтительнее просроченного (австралийская «The Coca-Cola Company» с LAPSED — не американская).
    Название с кириллицей не ищется: ключ её выбрасывает, и «Lotte Рус» совпало бы с любой Lotte."""
    key = name_key(raw)
    if not key or _CYRILLIC.search(raw):
        return []
    hits = [r for r in gleif.search(raw) if r.entity_status == "ACTIVE" and not is_person(r)
            and key in {name_key(n) for n in r.names or (r.name,)}]
    return [r for r in hits if r.lei_status in VALID_LEI] or [r for r in hits if r.lei_status == "LAPSED"]


def resolve_foreign(gleif, llm, raw: str, brands: list[str], min_conf: float,
                    profiles: Sequence[Profile]) -> tuple[LeiRecord | None, float]:
    candidates = gleif_candidates(gleif, raw)
    if not candidates or llm is None:
        return None, 0.0
    lines = [f"{latin_name(r)} | {r.country or '-'} | LEI {'выдан' if r.lei_status in VALID_LEI else 'просрочен'}"
             for r in candidates]
    context = FOREIGN_CONTEXT.format(sections=", ".join(p.name for p in profiles), brands=", ".join(brands) or "-")
    index, confidence = choose_candidate(llm, query=raw, context=context, candidates=lines)
    if index is None or confidence < min_conf:
        return None, confidence
    return candidates[index], confidence


def _save_org(con: sqlite3.Connection, c: OrgCandidate) -> str:
    return store.upsert_org(con, store.Org(id=store.ru_org_id(c.inn), name=c.name_short or c.name_full, kind="ru",
                                           country="RU", inn=c.inn, ogrn=c.ogrn, okved=c.okved))


def _same_name(candidates, query: str) -> list[OrgCandidate]:
    return [c for c in candidates or [] if c.active and query in (org_query(c.name_short), org_query(c.name_full))]


def exact_org(con: sqlite3.Connection, egrul, name: str) -> str | None:
    """Владелец со страницы (шаг gaps) или из пояснений ГИР БО (шаг girbo): только дословное совпадение названия без
    ОПФ — так его сверяет recheck — и только единственное во всей выдаче поиска по точному наименованию: выдача,
    не уместившаяся на странице, совпадением не считается. Если совпадение не единственное или выдача не уместилась, а
    в названии одна ОПФ (вызывающий оставляет её, только если она есть в цитате, — norm.searchable_name), поиск
    повторяется с формой и берутся совпадения той же формы — опять только единственное (решение владельца 2026-10-15:
    «ПАО АФК «Система»» и действующее ООО «АФК «Система»»)."""
    query = org_query(name)
    found = egrul.search_exact(query)
    exact = _same_name(found, query)
    forms = org_forms(name)
    if (found is None or len(exact) > 1) and len(forms) == 1:
        exact = [c for c in _same_name(egrul.search_exact(name), query)
                 if forms & (org_forms(c.name_short or "") | org_forms(c.name_full or ""))]
    return _save_org(con, exact[0]) if len(exact) == 1 else None


def _mark(con, name_norm: str, org_id: str | None, status: str, confidence: float | None, method: str | None) -> None:
    con.execute("UPDATE manufacturer_name SET org_id = ?, status = ?, confidence = ?, method = ?, resolved_at = ? "
                "WHERE name_norm = ?", (org_id, status, confidence, method, clock.now_iso(), name_norm))


def link_brands(con: sqlite3.Connection, settings) -> tuple[int, int]:
    """Звенья «бренд → производитель» по строкам полки: юрлицо пары — makers.label_orgs. Утверждение с карточки строки
    (у прежней пары — прежние method и confidence названия) и, если у пары своя декларация (makers.REGISTRY), —
    утверждение из реестра с номером декларации. Пара из settings.label_errors (ошибка карточки) звена не получает.
    Возвращает (новые утверждения с карточек, новые утверждения из реестра)."""
    retailer_inns = [inn for inns in settings.retailer_inns.values() for inn in inns]
    orgs = makers.label_orgs(con, retailer_inns)
    banned = store.label_error_brands(con, settings.label_errors)
    names = {r[0]: (r[1], r[2], r[3]) for r in con.execute(
        "SELECT name_norm, org_id, method, confidence FROM manufacturer_name WHERE status = 'resolved'")}
    checks = {(r[0], r[1]): (r[2], r[3], r[4], r[5]) for r in con.execute(
        "SELECT brand_id, name_norm, outcome, org_id, source_id, decl_no FROM maker_check")}
    rows = con.execute("SELECT brand_id, manufacturer_norm, source_id FROM shelf_item "
                       "WHERE COALESCE(manufacturer_norm, '') != ''").fetchall()
    cards = registry = 0
    with tx(con):
        for brand_id, norm, source_id in rows:
            org = orgs.get((brand_id, norm))
            if org is None or (norm, brand_id) in banned:
                continue
            subject, obj = store.ref("brand", brand_id), store.ref("org", org)
            prior = names.get(norm)
            method, confidence = prior[1:] if prior and prior[0] == org else ("parser", 1.0)
            cards += bool(store.add_claim(con, subject=subject, relation="manufacturer", obj=obj, source_id=source_id,
                                          method=method, confidence=confidence))
            outcome, checked_org, decl_source, decl_no = checks.get((brand_id, norm), (None,) * 4)
            if outcome in makers.REGISTRY and checked_org == org and decl_source:
                registry += bool(store.add_claim(con, subject=subject, relation="manufacturer", obj=obj,
                                                 source_id=decl_source, method="parser", quote=decl_no))
    return cards, registry


LIQUIDATED = "ликвидировано"
_CARD_OUTCOMES = ("replaced", "new", "new_section")


def _reject(con: sqlite3.Connection, where: str, value: str, reason: str) -> None:
    with tx(con):
        con.execute(f"UPDATE maker_check SET rejected = ?, rejected_at = ? WHERE {where} = ? AND org_id IS NULL",
                    (reason, clock.now_iso(), value))


def _waiting(rows, retry: str) -> list[str]:
    """Значения (ИНН или название), которых ждут пары без юрлица: ликвидированное не запрашивается больше никогда,
    прочий отказ — через RETRY_DAYS."""
    blocked = {r[0] for r in rows if r[1] == LIQUIDATED or (r[1] and (r[2] or "") >= retry)}
    return sorted({r[0] for r in rows} - blocked)


def run(con: sqlite3.Connection, egrul, settings, gleif=None) -> dict[str, int]:
    """Юрлица пар по сверке с реестром деклараций (maker_check, шаг declarations): российское — по выписке ЕГРЮЛ
    найденного ИНН (ликвидированное не принимается), зарубежное — единственная действующая запись GLEIF с названием из
    декларации; gleif=None — без зарубежных. Затем звенья брендов (link_brands). Поиска ЕГРЮЛ по названию и LLM здесь
    нет: новое звено — только когда этикетка и реестр называют одно юрлицо (решение владельца 2026-10-21)."""
    counts = {"cards": 0, "rejected": 0, "foreign": 0, "claims": 0, "registry_claims": 0, "errors": 0, "stopped": 0}
    retry = clock.days_ago_iso(RETRY_DAYS)
    marks = ", ".join("?" * len(_CARD_OUTCOMES))
    rows = con.execute(f"SELECT inn, rejected, rejected_at FROM maker_check WHERE outcome IN ({marks}) "
                       f"AND inn IS NOT NULL AND org_id IS NULL", _CARD_OUTCOMES).fetchall()
    for inn in _waiting(rows, retry):
        if egrul.used >= egrul.limit * LIMIT_SHARE:
            counts["stopped"] = 1
            break
        try:
            card, _ = egrul.company(inn)
        except EgrulLimit:
            counts["stopped"] = 1
            break
        except EgrulError:  # выписка не получилась — повтор через RETRY_DAYS
            _reject(con, "inn", inn, "выписка не получена")
            counts["errors"] += 1
            continue
        if card.liquidated:
            _reject(con, "inn", inn, LIQUIDATED)
            counts["rejected"] += 1
            continue
        with tx(con):
            org_id = owners.upsert_card_org(con, card)
            con.execute("UPDATE maker_check SET org_id = ?, rejected = NULL, rejected_at = NULL "
                        "WHERE inn = ? AND org_id IS NULL", (org_id, inn))
        counts["cards"] += 1
    if gleif is not None:
        rows = con.execute("SELECT foreign_name, rejected, rejected_at FROM maker_check WHERE outcome = 'foreign' "
                           "AND foreign_name IS NOT NULL AND org_id IS NULL").fetchall()
        for name in _waiting(rows, retry):
            try:
                found = gleif_candidates(gleif, name)
            except FetchError:
                _reject(con, "foreign_name", name, "GLEIF недоступен")
                counts["errors"] += 1
                continue
            if len(found) != 1:  # тёзки или нет записи: зарубежное название без ИНН одно не решает
                _reject(con, "foreign_name", name, f"GLEIF: записей {len(found)}")
                counts["rejected"] += 1
                continue
            with tx(con):
                org_id = foreign.org_for_record(con, found[0])
                con.execute("UPDATE maker_check SET org_id = ?, rejected = NULL, rejected_at = NULL "
                            "WHERE foreign_name = ? AND org_id IS NULL", (org_id, name))
            counts["foreign"] += 1
    counts["claims"], counts["registry_claims"] = link_brands(con, settings)
    return counts
