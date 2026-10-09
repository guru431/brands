"""Шаг 2. Производитель с этикетки → юрлицо с ИНН: поиск в ЕГРЮЛ, точное совпадение или выбор LLM из кандидатов."""
from __future__ import annotations

import sqlite3

from brands import clock, store
from brands.db import tx
from brands.llm import LlmError, choose_candidate
from brands.norm import org_query
from brands.sources.egrul import EgrulError, EgrulLimit, OrgCandidate

CONTEXT = "Производитель безалкогольных напитков или пива; название взято с этикетки товара в «Магните»."
RETRY_DAYS = 30


def _describe(c: OrgCandidate) -> str:
    state = "действует" if c.active else "ликвидирована"
    return f"{c.name_full or c.name_short} | ИНН {c.inn} | ОКВЭД {c.okved or '-'} | регион {c.region or '-'} | {state}"


def resolve_name(egrul, llm, raw: str, min_conf: float) -> tuple[OrgCandidate | None, float, str]:
    query = org_query(raw)
    candidates, _ = egrul.search(query)
    active = [c for c in candidates if c.active][:10]
    exact = [c for c in active if query in (org_query(c.name_short), org_query(c.name_full))]
    if len(exact) == 1:
        return exact[0], 1.0, "parser"
    if not active or llm is None:
        return None, 0.0, "parser"
    index, confidence = choose_candidate(llm, query=raw, context=CONTEXT, candidates=[_describe(c) for c in active])
    if index is None or confidence < min_conf:
        return None, confidence, "llm"
    return active[index], confidence, "llm"


def _save_org(con: sqlite3.Connection, c: OrgCandidate) -> str:
    return store.upsert_org(con, store.Org(id=store.ru_org_id(c.inn), name=c.name_short or c.name_full, kind="ru",
                                           country="RU", inn=c.inn, ogrn=c.ogrn, okved=c.okved))


def exact_org(con: sqlite3.Connection, egrul, name: str) -> str | None:
    candidate, _, _ = resolve_name(egrul, None, name, 1.0)
    return _save_org(con, candidate) if candidate else None


def _mark(con, name_norm: str, org_id: str | None, status: str, confidence: float | None, method: str | None) -> None:
    con.execute("UPDATE manufacturer_name SET org_id = ?, status = ?, confidence = ?, method = ?, resolved_at = ? "
                "WHERE name_norm = ?", (org_id, status, confidence, method, clock.now_iso(), name_norm))


def link_brands(con: sqlite3.Connection) -> int:
    rows = con.execute(
        "SELECT s.brand_id, s.source_id, m.org_id, m.method, m.confidence FROM shelf_item s "
        "JOIN manufacturer_name m ON m.name_norm = s.manufacturer_norm WHERE m.status = 'resolved'").fetchall()
    created = 0
    with tx(con):
        for r in rows:
            if store.add_claim(con, subject=store.ref("brand", r["brand_id"]), relation="manufacturer",
                               obj=store.ref("org", r["org_id"]), source_id=r["source_id"], method=r["method"],
                               confidence=r["confidence"]):
                created += 1
    return created


def run(con: sqlite3.Connection, egrul, llm, settings) -> dict[str, int]:
    counts = {"resolved": 0, "unresolved": 0, "errors": 0, "claims": 0, "stopped": 0}
    pending = con.execute(
        "SELECT name_norm, raw_name FROM manufacturer_name WHERE status = 'pending' "
        "OR (status = 'unresolved' AND resolved_at < ?) ORDER BY name_norm", (clock.days_ago_iso(RETRY_DAYS),),
    ).fetchall()
    for row in pending:
        if len(row["name_norm"]) < 4:  # по трём буквам поиск ЕГРЮЛ даёт сотни случайных юрлиц
            with tx(con):
                _mark(con, row["name_norm"], None, "unresolved", None, None)
            counts["unresolved"] += 1
            continue
        try:
            candidate, confidence, method = resolve_name(egrul, llm, row["raw_name"], settings.llm_min_confidence)
        except EgrulLimit:
            counts["stopped"] = 1
            break
        except (EgrulError, LlmError):
            # отказ — не повод повторять каждую ночь (спецификация 4.3): следующая попытка через RETRY_DAYS
            with tx(con):
                _mark(con, row["name_norm"], None, "unresolved", None, None)
            counts["errors"] += 1
            continue
        with tx(con):
            if candidate is None:
                _mark(con, row["name_norm"], None, "unresolved", confidence, method)
                counts["unresolved"] += 1
            else:
                _mark(con, row["name_norm"], _save_org(con, candidate), "resolved", confidence, method)
                counts["resolved"] += 1
    counts["claims"] = link_brands(con)
    return counts
