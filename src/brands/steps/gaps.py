"""Шаг 6. Пробелы: для оборванных цепочек — факты из открытых источников (Tavily + LLM с проверкой цитат)."""
from __future__ import annotations

import sqlite3

from brands import clock, store
from brands.db import tx
from brands.evidence import org_websites, page_kind, quote_ref, registrable_domain, verify_quote
from brands.http import FetchError
from brands.llm import ExtractedClaim, LlmError, extract_ownership
from brands.persons import foreign_holder_is_org
from brands.sources.egrul import EgrulError, EgrulLimit
from brands.sources.tavily import TavilyError

GAP_ENDS = ("end:foreign_untraced", "end:ao_not_disclosed", "end:not_researched")
RECHECK_DAYS = 30


def gap_orgs(con: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(GAP_ENDS))
    return con.execute(
        "SELECT DISTINCT o.* FROM org o JOIN claim c ON c.subject = 'org:' || o.id AND c.relation = 'chain_end' "
        f"AND c.object IN ({marks}) WHERE NOT EXISTS (SELECT 1 FROM claim c2 JOIN source s ON s.id = c2.source_id "
        "WHERE c2.subject = c.subject AND c2.relation = 'owner' AND s.kind = 'registry') "
        "AND (o.gaps_checked_at IS NULL OR o.gaps_checked_at < ?) "
        "ORDER BY o.gaps_checked_at IS NOT NULL, o.gaps_checked_at LIMIT ?",
        (*GAP_ENDS, clock.days_ago_iso(RECHECK_DAYS), limit)).fetchall()


def queries(org: sqlite3.Row) -> list[str]:
    if org["kind"] == "foreign":
        name = org["name_en"] or org["name"]
        return [f'"{name}" parent company shareholders', f'"{name}" listed on stock exchange']
    return [f'"{org["name"]}" акционеры владелец']


def accept(claim: ExtractedClaim, text: str, subject_names: list[str]) -> bool:
    """Правила приёма утверждения LLM (цитата, физлица, признак юрлица); те же — при перепроверке (recheck)."""
    if claim.object_type == "person":
        return False
    if not any(verify_quote(claim.quote, text, mentions=[n]) for n in subject_names):
        return False
    if claim.relation == "owner" and claim.object_type == "company":
        if claim.object_country != "RU" and not foreign_holder_is_org(claim.object_name):
            return False  # нет признака юрлица — возможно, человек (спецификация, 3.6)
        return bool(claim.object_name) and verify_quote(claim.quote, text, mentions=[claim.object_name])
    return True


def _write(con: sqlite3.Connection, org: sqlite3.Row, claim: ExtractedClaim, source_id: int, resolve_ru) -> bool:
    subject, ref = store.ref("org", org["id"]), quote_ref(claim.quote)
    if claim.relation == "listed":
        return bool(store.add_claim(con, subject=subject, relation="chain_end", obj="end:public_company",
                                    source_id=source_id, method="llm", quote=ref))
    if claim.object_type in ("state", "fund"):
        return bool(store.add_claim(con, subject=subject, relation="chain_end", obj=f"end:{claim.object_type}",
                                    source_id=source_id, method="llm", quote=ref, share_exact=claim.share))
    if claim.object_country == "RU":
        try:
            target = resolve_ru(claim.object_name) if resolve_ru else None
        except EgrulLimit:
            raise  # капча или лимит — не «не нашли»: шаг останавливается, юрлицо остаётся в очереди
        except (EgrulError, store.StoreError):  # не нашли или кандидат с испорченным ИНН — связи нет
            target = None
    else:
        target = store.find_org_by_name(con, claim.object_name, claim.object_country)
        if target is None:
            target = store.upsert_org(con, store.Org(
                id=store.foreign_org_id(country=claim.object_country, name=claim.object_name),
                name=claim.object_name, name_en=claim.object_name, kind="foreign", country=claim.object_country))
    if target is None or target == org["id"]:
        return False
    return bool(store.add_claim(con, subject=subject, relation="owner", obj=store.ref("org", target),
                                source_id=source_id, method="llm", quote=ref, share_exact=claim.share,
                                valid_from=claim.date))


def run(con: sqlite3.Connection, tavily, llm, settings, *, resolve_ru=None) -> dict[str, int]:
    counts = {"orgs": 0, "hits": 0, "claims": 0, "rejected": 0, "stopped": 0, "errors": 0}
    websites = org_websites(con)
    for org in gap_orgs(con, settings.gaps_max_orgs):
        names = [n for n in (org["name"], org["name_en"]) if n]
        try:
            hits = [hit for query in queries(org) for hit in tavily.search(query)]
        except (TavilyError, FetchError):
            counts["stopped"] = counts["errors"] = 1
            break
        counts["orgs"] += 1
        try:
            for hit in hits:
                counts["hits"] += 1
                try:
                    extracted = extract_ownership(llm, subject=org["name_en"] or org["name"], text=hit.text)
                except LlmError:
                    continue
                accepted = [c for c in extracted if accept(c, hit.text, names)]
                counts["rejected"] += len(extracted) - len(accepted)
                if not accepted:
                    continue
                with tx(con):
                    content = hit.text.encode("utf-8")
                    source_id = store.add_source(con, url=hit.url,
                                                 kind=page_kind(hit.url, websites, settings.company_domains),
                                                 publisher=registrable_domain(hit.url), content=content)
                    store.save_copy(settings.cache_dir, content)
                    for claim in accepted:
                        counts["claims"] += int(_write(con, org, claim, source_id, resolve_ru))
        except EgrulLimit:
            counts["stopped"] = 1  # юрлицо не отмечается проверенным — следующий запуск начнёт с него
            break
        with tx(con):
            con.execute("UPDATE org SET gaps_checked_at = ? WHERE id = ?", (clock.now_iso(), org["id"]))
    return counts
