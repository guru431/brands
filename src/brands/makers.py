"""Юрлицо пары «бренд + производитель с этикетки» — одно правило для шага manufacturers, сборки (resolve.shelf_makers)
и перепроверки (recheck): новое звено — только по сверке с реестром деклараций (maker_check), прежнее — пока реестр
ему строго не противоречит (спецификация 2026-10-21-brands-declarations, раздел 4)."""
from __future__ import annotations

import sqlite3
from collections.abc import Collection

# исходы, у которых есть декларация самой пары: звено получает и утверждение из реестра
REGISTRY = ("confirmed", "replaced", "new")
OWN_ORG = ("confirmed", "replaced", "new", "new_section", "foreign")


def legacy_links(con: sqlite3.Connection) -> set[tuple[str, str]]:
    return {(s.removeprefix("brand:"), o.removeprefix("org:")) for s, o in con.execute(
        "SELECT c.subject, c.object FROM claim c JOIN source s ON s.id = c.source_id "
        "LEFT JOIN manufacturer_inferred i ON i.claim_id = c.id "
        "WHERE c.relation = 'manufacturer' AND i.claim_id IS NULL AND NOT EXISTS ("
        "SELECT 1 FROM claim_check k WHERE k.claim_id = c.id AND k.checked_at >= s.retrieved_at "
        "AND k.id = (SELECT MAX(last.id) FROM claim_check last WHERE last.claim_id = c.id "
        "AND last.checked_at >= s.retrieved_at AND last.result IN ('confirmed', 'refuted')) AND k.result = 'refuted')")}


def label_orgs(con: sqlite3.Connection, retailer_inns: Collection[str]) -> dict[tuple[str, str], str | None]:
    """Пара строк полки (brand_id, manufacturer_norm) → id юрлица (без «org:») или None. По сверке — юрлицо из
    maker_check (пока manufacturers его не завёл — None), у removed — None. Без сверки (none или строки нет) — прежнее
    юрлицо названия, но только если звено «бренд → производитель» к нему уже стоит или это сама сеть: прежнее
    сопоставление по догадке новых звеньев не даёт."""
    claimed = legacy_links(con)
    retailers = {f"ru:{inn}" for inn in retailer_inns}
    out: dict[tuple[str, str], str | None] = {}
    for brand_id, norm, outcome, checked_org, prior in con.execute(
            "SELECT DISTINCT s.brand_id, s.manufacturer_norm, k.outcome, "
            "CASE WHEN o.status = 'liquidated' OR (o.kind = 'ru' AND o.name = o.inn AND c.org_id IS NULL) "
            "THEN NULL ELSE k.org_id END, CASE WHEN p.status != 'liquidated' THEN m.org_id END FROM shelf_item s "
            "LEFT JOIN maker_check k ON k.brand_id = s.brand_id AND k.name_norm = s.manufacturer_norm "
            "LEFT JOIN org o ON o.id = k.org_id LEFT JOIN org_card c ON c.org_id = o.id "
            "LEFT JOIN manufacturer_name m ON m.name_norm = s.manufacturer_norm AND m.status = 'resolved' "
            "LEFT JOIN org p ON p.id = m.org_id "
            "WHERE COALESCE(s.manufacturer_norm, '') != ''"):
        if outcome in OWN_ORG:
            out[(brand_id, norm)] = checked_org
        elif outcome == "removed":
            out[(brand_id, norm)] = None
        else:
            out[(brand_id, norm)] = prior if prior and ((brand_id, prior) in claimed or prior in retailers) else None
    return out
