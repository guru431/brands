"""Шаг 2. Производитель с этикетки → юрлицо: только по сверке пары «бренд + этикетка» с реестром деклараций
(maker_check, шаг declarations). Российское юрлицо — выписка ЕГРЮЛ по ИНН из реестра, зарубежное — единственная
действующая запись GLEIF с названием из декларации. Поиска ЕГРЮЛ по названию и LLM в выборе производителя нет
(решение владельца 2026-10-21); exact_org — точный поиск владельца для шагов gaps и girbo."""
from __future__ import annotations

import re
import sqlite3

from brands import clock, makers, store
from brands.db import tx
from brands.http import FetchError
from brands.norm import org_forms, org_query
from brands.sources.egrul import EgrulError, EgrulLimit, EgrulServiceError, OrgCandidate
from brands.sources.gleif import VALID_LEI, LeiRecord, is_person, name_key
from brands.steps import foreign, owners

_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
RETRY_DAYS = 30
# Доля лимита ЕГРЮЛ за запуск, которую шаг может потратить: остаток — шагу owners, он идёт следом в том же цикле.
# Без остатка владельцы новых изготовителей ищутся лишь следующими ночами, и цепочки, достроенные позже, сдвигают
# верхних владельцев уже опубликованных брендов — предохранитель (сборки 20–21).
LIMIT_SHARE = 2 / 3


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
        exact = _same_name(egrul.search_exact(name), query)
    if len(forms) == 1:
        exact = [c for c in exact if forms & (org_forms(c.name_short or "") | org_forms(c.name_full or ""))]
    return _save_org(con, exact[0]) if len(exact) == 1 else None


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
            outcome, checked_org, decl_source, decl_no = checks.get((brand_id, norm), (None,) * 4)
            card = store.add_claim(con, subject=subject, relation="manufacturer", obj=obj, source_id=source_id,
                                   method=method, confidence=confidence)
            cards += bool(card)
            if card and outcome == "new_section":
                con.execute("INSERT OR IGNORE INTO manufacturer_inferred VALUES (?)", (card,))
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
    """Юрлица пар по сверке с реестром деклараций (maker_check, шаг declarations): российское — уже заведённое и
    действующее, иначе по выписке ЕГРЮЛ найденного ИНН (ликвидированное не принимается; замены, replaced, — первыми),
    зарубежное — единственная действующая запись GLEIF с названием из
    декларации; gleif=None — без зарубежных. Затем звенья брендов (link_brands). Поиска ЕГРЮЛ по названию и LLM здесь
    нет: новое звено — только когда этикетка и реестр называют одно юрлицо (решение владельца 2026-10-21)."""
    counts = {"cards": 0, "known": 0, "rejected": 0, "foreign": 0, "claims": 0, "registry_claims": 0, "errors": 0,
              "stopped": 0}
    retry = clock.days_ago_iso(RETRY_DAYS)
    marks = ", ".join("?" * len(_CARD_OUTCOMES))
    with tx(con):
        con.execute(f"UPDATE maker_check SET org_id = NULL WHERE outcome IN ({marks}) AND org_id IN ("
                    "SELECT o.id FROM org o LEFT JOIN org_card c ON c.org_id = o.id "
                    "WHERE o.kind = 'ru' AND (o.status = 'liquidated' OR (o.name = o.inn AND c.org_id IS NULL)))",
                    _CARD_OUTCOMES)
    rows = con.execute(f"SELECT inn, rejected, rejected_at, outcome FROM maker_check WHERE outcome IN ({marks}) "
                       f"AND inn IS NOT NULL AND org_id IS NULL", _CARD_OUTCOMES).fetchall()
    # у replaced прежнее звено уже снято (makers.label_orgs) — до выписки нового ИНН у бренда нет производителя
    first = {r[0] for r in rows if r[3] == "replaced"}
    for inn in sorted(_waiting(rows, retry), key=lambda inn: inn not in first):
        known = con.execute("SELECT id FROM org JOIN org_card ON org_card.org_id = org.id "
                            "WHERE id = ? AND status = 'active'", (store.ru_org_id(inn),)).fetchone()
        if known:  # юрлицо уже заведено по выписке (шаг owners, другая пара) — выписка не нужна
            with tx(con):
                con.execute("UPDATE maker_check SET org_id = ?, rejected = NULL, rejected_at = NULL "
                            "WHERE inn = ? AND org_id IS NULL", (known[0], inn))
            counts["known"] += 1
            continue
        if egrul.used >= egrul.limit * LIMIT_SHARE:
            counts["stopped"] = 1
            break
        try:
            card, _ = egrul.company(inn)
        except EgrulLimit:
            counts["stopped"] = 1
            break
        except EgrulServiceError:
            counts["errors"] += 1  # сбой ФНС не откладывает пару на RETRY_DAYS
            continue
        except EgrulError:  # выписка не получилась — повтор через RETRY_DAYS
            _reject(con, "inn", inn, "выписка не получена")
            counts["errors"] += 1
            continue
        if card.liquidated:
            with tx(con):
                owners.upsert_card_org(con, card)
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
