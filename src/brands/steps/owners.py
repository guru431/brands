"""Шаг 4. Учредители: вверх по цепочке российских юрлиц по выпискам ЕГРЮЛ, с причинами конца цепочки."""
from __future__ import annotations

import sqlite3

from brands import clock, countries, store
from brands.db import tx
from brands.sources.egrul import CompanyCard, EgrulError, EgrulLimit, EgrulServiceError

AO_PREFIX = "122"
PAO_CODE = "12247"
EGRUL_URL = "https://egrul.nalog.ru/#inn={inn}"


def upsert_card_org(con: sqlite3.Connection, card: CompanyCard) -> str:
    """Юрлицо по выписке ЕГРЮЛ: название, ОГРН, ОПФ, ОКВЭД, сайт и статус — без учредителей."""
    with tx(con):
        org_id = store.upsert_org(con, store.Org(id=store.ru_org_id(card.inn), name=card.name or card.inn,
                                                name_en=card.name_en, kind="ru", country="RU", inn=card.inn, ogrn=card.ogrn,
                                                opf_code=card.opf_code, okved=card.okved, website=card.website,
                                                status="liquidated" if card.liquidated else "active"))
        con.execute("INSERT OR IGNORE INTO org_card(org_id) VALUES (?)", (org_id,))
    return org_id


def apply_card(con: sqlite3.Connection, org_id: str, card: CompanyCard, source_id: int) -> list[str]:
    subject = store.ref("org", org_id)
    upsert_card_org(con, card)
    discovered: list[str] = []
    controlled = False
    founders = [f for f in card.founders_ru if f.inn != card.inn]
    # При наличии регистратора старые миноритарии при создании АО не описывают текущий состав.
    shares = [f.share for f in [*founders, *card.founders_foreign]] + [card.persons_share, card.state_share]
    historical = ((card.opf_code or "").startswith(AO_PREFIX) and card.opf_code != PAO_CODE
                  and card.register_holder and not card.restricted and all((s or 0) <= 50 for s in shares)
                  and sum(s or 0 for s in shares) < 100)
    for f in founders:
        if historical or f.restricted:
            continue
        oid = store.upsert_org(con, store.Org(id=store.ru_org_id(f.inn), name=f.name, kind="ru", country="RU",
                                              inn=f.inn, ogrn=f.ogrn))
        store.add_claim(con, subject=subject, relation="owner", obj=store.ref("org", oid), source_id=source_id,
                        method="parser", share_exact=f.share, valid_from=f.since)
        discovered.append(oid)
        controlled |= (f.share or 0) > 50
    for f in card.founders_foreign:
        if historical or f.restricted:
            continue
        cc = countries.to_iso(f.country_raw)
        oid = (store.find_foreign_org(con, cc, f.reg_no)
               or store.foreign_org_id(country=cc, reg_no=f.reg_no, name=f.name))
        store.upsert_org(con, store.Org(id=oid, name=f.name or oid, kind="foreign", country=cc,
                                        country_raw=f.country_raw, reg_no=f.reg_no))
        store.add_claim(con, subject=subject, relation="owner", obj=store.ref("org", oid), source_id=source_id,
                        method="parser", share_exact=f.share, valid_from=f.since)
        controlled |= (f.share or 0) > 50
    has_orgs = not historical and bool(founders or card.founders_foreign)
    ends: list[tuple[str, float | None]] = []
    if not historical and card.persons_count:
        ends.append(("persons", card.persons_share))
    if not historical and card.has_state:
        ends.append(("state", card.state_share))
    if not historical and card.funds_count:
        ends.append(("fund", None))
    if card.restricted:
        ends.append(("access_restricted", None))
    if card.opf_code and card.opf_code.startswith(AO_PREFIX):
        if card.opf_code == PAO_CODE and not controlled:
            ends.append(("public_company", None))
        elif not has_orgs and not ends:
            ends.append(("ao_not_disclosed", None))
    if not has_orgs and not ends:
        ends.append(("not_researched", None))
    for code, share in ends:
        store.add_claim(con, subject=subject, relation="chain_end", obj=f"end:{code}", source_id=source_id,
                        method="parser", share_exact=share)
    con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (clock.now_iso(), org_id))
    return discovered


def _due_ids(con: sqlite3.Connection, max_age_days: int) -> list[str]:
    rows = con.execute(
        "SELECT id FROM org WHERE kind = 'ru' AND status != 'liquidated' AND (owners_checked_at IS NULL OR owners_checked_at < ?) "
        "ORDER BY owners_checked_at IS NOT NULL, owners_checked_at", (clock.days_ago_iso(max_age_days),))
    return [r["id"] for r in rows]


def _is_due(con: sqlite3.Connection, org_id: str, max_age_days: int) -> bool:
    row = con.execute("SELECT owners_checked_at FROM org WHERE id = ? AND status != 'liquidated'", (org_id,)).fetchone()
    return row is not None and (row[0] is None or row[0] < clock.days_ago_iso(max_age_days))


def run(con: sqlite3.Connection, egrul, settings, *, max_age_days: int = 7, max_orgs: int = 1000) -> dict[str, int]:
    counts = {"checked": 0, "errors": 0, "stopped": 0}
    queue = _due_ids(con, max_age_days)
    seen: set[str] = set()
    while queue and counts["checked"] + counts["errors"] < max_orgs:  # сбойный запрос — тоже запрос
        org_id = queue.pop(0)
        if org_id in seen:
            continue
        seen.add(org_id)
        inn = org_id.split(":", 1)[1]
        try:
            card, copy_bytes = egrul.company(inn)
        except EgrulLimit:
            counts["stopped"] = 1
            break
        except EgrulServiceError:
            counts["errors"] += 1  # источник недоступен: owners_checked_at остаётся прежним
            continue
        except EgrulError:
            # ошибка по этому ИНН — следующая попытка при плановой перепроверке, не каждую ночь
            with tx(con):
                con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (clock.now_iso(), org_id))
            counts["errors"] += 1
            continue
        try:
            with tx(con):
                source_id = store.add_source(con, url=EGRUL_URL.format(inn=inn), kind="registry", publisher="egrul",
                                             content=copy_bytes)
                store.save_copy(settings.cache_dir, copy_bytes)
                discovered = apply_card(con, org_id, card, source_id)
        except (store.StoreError, KeyError, TypeError):
            # испорченный ответ по одному юрлицу: отложить до следующей перепроверки, очередь не держать
            with tx(con):
                con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (clock.now_iso(), org_id))
            counts["errors"] += 1
            continue
        counts["checked"] += 1
        queue += [o for o in discovered if o not in seen and _is_due(con, o, max_age_days)]
    return counts
