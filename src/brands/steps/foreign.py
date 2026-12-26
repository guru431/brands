"""Шаг 5. Иностранные звенья: материнские компании по GLEIF; без родителя — конец цепочки с причиной."""
from __future__ import annotations

import sqlite3

from brands import clock, store
from brands.db import tx
from brands.http import FetchError
from brands.sources.gleif import PERSON_REASONS, GleifRecordError, LeiRecord, is_person, latin_name


def _due_ids(con: sqlite3.Connection, cutoff: str) -> list[str]:
    rows = con.execute(
        "SELECT id FROM org WHERE kind = 'foreign' AND (owners_checked_at IS NULL OR owners_checked_at < ?) "
        "ORDER BY owners_checked_at IS NOT NULL, owners_checked_at", (cutoff,))
    return [r["id"] for r in rows]


def org_for_record(con: sqlite3.Connection, record: LeiRecord) -> str:
    """Юрлицо по записи GLEIF — родитель (шаг foreign) или производитель с этикетки (шаг manufacturers): уже
    известное по LEI или по рег. номеру (участник из выписки ЕГРЮЛ, LEI у него ещё нет) либо новое. Название —
    латиницей (latin_name): юридическое бывает на языке страны."""
    row = con.execute("SELECT id FROM org WHERE lei = ?", (record.lei,)).fetchone()
    if row:
        return row["id"]
    name = latin_name(record)
    known = store.find_foreign_org(con, record.country, record.registered_as)
    if known:  # название из выписки не трогаем — как в check_org
        updated = con.execute("UPDATE org SET lei = ?, name_en = COALESCE(name_en, ?) "
                              "WHERE id = ? AND (lei IS NULL OR lei = ?)", (record.lei, name, known, record.lei))
        if not updated.rowcount:
            raise store.StoreError(f"GLEIF: конфликт LEI для {known}")
        return known
    oid = store.foreign_org_id(country=record.country, reg_no=record.registered_as, lei=record.lei)
    return store.upsert_org(con, store.Org(id=oid, name=name, name_en=name, kind="foreign", country=record.country,
                                           lei=record.lei, reg_no=record.registered_as))


def check_org(con: sqlite3.Connection, gleif, org: sqlite3.Row, counts: dict) -> tuple[list[str], int]:
    """Один запрос GLEIF по юрлицу: найденные родители и id источника (снимок, по которому пишутся утверждения)."""
    subject = store.ref("org", org["id"])
    lei, record, content, url = org["lei"], None, b"{}", ""
    if not lei:
        if org["reg_no"]:
            record, content, url = gleif.find(reg_no=org["reg_no"], country=org["country"])
        else:
            record, content, url = gleif.find(name=org["name_en"] or org["name"], country=org["country"])
        if record and is_person(record):  # LEI предпринимателя — имя человека, в name_en его не пишем
            record = None
        if record:
            lei = record.lei
            counts["found"] += 1
    discovered: list[str] = []
    if lei:  # запрос — до транзакции: на время ответа GLEIF база не занята (как egrul.company в owners)
        parent, content, url = gleif.parent(lei)
    with tx(con):
        if not lei:
            source_id = store.add_source(con, url=url, kind="registry", publisher="gleif", content=content)
            store.add_claim(con, subject=subject, relation="chain_end", obj="end:foreign_untraced",
                            source_id=source_id, method="parser")
        else:
            updated = con.execute("UPDATE org SET lei = ?, name_en = COALESCE(name_en, ?) "
                                  "WHERE id = ? AND (lei IS NULL OR lei = ?)",
                                  (lei, latin_name(record) if record else None, org["id"], lei))
            if not updated.rowcount:
                raise store.StoreError(f"GLEIF: конфликт LEI для {org['id']}")
            source_id = store.add_source(con, url=url, kind="registry", publisher="gleif", content=content)
            person = parent.record is not None and is_person(parent.record)  # родитель — предприниматель
            pid = org_for_record(con, parent.record) if parent.record and not person else None
            if pid and pid != org["id"]:
                store.add_claim(con, subject=subject, relation="owner", obj=store.ref("org", pid),
                                source_id=source_id, method="parser")
                counts["parents"] += 1
                discovered.append(pid)
            else:
                code = "persons" if person or parent.exception in PERSON_REASONS else "foreign_untraced"
                store.add_claim(con, subject=subject, relation="chain_end", obj=f"end:{code}", source_id=source_id,
                                method="parser")
        con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (clock.now_iso(), org["id"]))
    return discovered, source_id


def run(con: sqlite3.Connection, gleif, settings, *, max_age_days: int = 7, max_orgs: int = 1000) -> dict[str, int]:
    counts = {"checked": 0, "found": 0, "parents": 0, "errors": 0}
    cutoff = clock.days_ago_iso(max_age_days)
    queue = _due_ids(con, cutoff)
    seen: set[str] = set()
    while queue and counts["checked"] + counts["errors"] < max_orgs:  # сбойный запрос — тоже запрос
        org_id = queue.pop(0)
        if org_id in seen:
            continue
        seen.add(org_id)
        # Найденный родитель тоже проходит проверку давности перед запросом GLEIF.
        org = con.execute("SELECT * FROM org WHERE id = ? AND (owners_checked_at IS NULL OR owners_checked_at < ?)",
                          (org_id, cutoff)).fetchone()
        if org is None:
            continue
        try:
            discovered, _ = check_org(con, gleif, org, counts)
        except (GleifRecordError, store.StoreError, KeyError, TypeError, AttributeError):
            counts["errors"] += 1
            # Сбой одной записи не должен занимать квоту до следующей плановой проверки.
            with tx(con):
                con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (clock.now_iso(), org_id))
            continue
        except FetchError:
            counts["errors"] += 1
            continue
        counts["checked"] += 1
        queue += [o for o in discovered if o not in seen]
    return counts
