"""Шаг girbo (этап 2Б): акционеры АО из пояснений к годовой отчётности в ГИР БО (спецификация 2026-10-11-brands-stage2b-
girbo). Текст пояснений, картинки страниц и копии не сохраняются: в пояснениях ФИО директоров и акционеров-физлиц."""
from __future__ import annotations

import re
import sqlite3

from brands import clock, ocr, store
from brands.db import tx
from brands.evidence import quote_ref, verify_quote
from brands.llm import MAX_TEXT, Holder, LlmBadOutput, LlmError, extract_shareholders
from brands.norm import norm_name, org_query
from brands.persons import foreign_holder_is_org
from brands.sources.egrul import EgrulError, EgrulLimit
from brands.sources.girbo import PUBLISHER, GirboError, usable

# Слова, рядом с которыми в пояснениях пишут о владельцах (спецификация, 4.3).
KEYWORDS = re.compile(r"акционер|участник|основн\w*\s+обществ|материнск|конечн\w*\s+контрол|бенефициар"
                      r"|связанн\w*\s+сторон|уставн\w*\s+капитал", re.IGNORECASE)
WINDOW = 1500
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
TARGET_END = "end:ao_not_disclosed"
COUNTS = ("orgs", "documents", "ocr_pages", "claims", "rejected", "unresolved", "ultimate_only", "not_found",
          "no_notes", "stale", "too_long", "no_mentions", "no_holders", "bad_output", "unchanged", "errors", "stopped")


def fragments(text: str) -> str:
    """Окна ±WINDOW вокруг упоминаний владельцев, пересекающиеся склеены, по порядку документа, не длиннее MAX_TEXT;
    упоминаний нет — пустая строка (LLM не вызывается)."""
    spans: list[list[int]] = []
    for m in KEYWORDS.finditer(text):
        start, end = max(0, m.start() - WINDOW), min(len(text), m.end() + WINDOW)
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return "\n…\n".join(text[s:e] for s, e in spans)[:MAX_TEXT]


def _russian(holder: Holder) -> bool:
    """Российская компания: страна RU или страна не названа, а название кириллицей."""
    return holder.object_country == "RU" or (holder.object_country is None
                                             and bool(_CYRILLIC.search(holder.object_name)))


def accept(holder: Holder, text: str) -> bool:
    """Правила приёма (спецификация, 5.2). Цитата — в полном тексте документа; субъект она называть не обязана:
    документ найден по ИНН, а компания зовёт себя в нём «Общество». У компании название — в цитате, у иностранной —
    ещё и признак юрлица: без него это может быть человек («Иванов Б.В.»)."""
    if not verify_quote(holder.quote, text):
        return False
    if holder.object_type != "company":
        return True
    if not holder.object_name or not verify_quote(holder.quote, text, mentions=[holder.object_name]):
        return False
    return _russian(holder) or foreign_holder_is_org(holder.object_name)


def quoted_inn(holder: Holder) -> str | None:
    """ИНН из ответа LLM — только если он есть в цитате: иначе модель могла его придумать."""
    return holder.object_inn if holder.object_inn and holder.object_inn in re.findall(r"\d+", holder.quote) else None


def _target(con: sqlite3.Connection, holder: Holder, resolve_ru) -> str | None:
    """id юрлица-акционера: российское — по ИНН из цитаты или точным совпадением в ЕГРЮЛ, иностранное — по названию."""
    if _russian(holder):
        inn = quoted_inn(holder)
        if inn:
            org_id = store.ru_org_id(inn)
            if con.execute("SELECT 1 FROM org WHERE id = ?", (org_id,)).fetchone() is None:  # имя из ЕГРЮЛ не трогаем
                store.upsert_org(con, store.Org(id=org_id, name=holder.object_name, kind="ru", country="RU", inn=inn))
            return org_id
        try:
            return resolve_ru(holder.object_name) if resolve_ru else None
        except EgrulLimit:
            raise  # капча или лимит — не «не нашли»: шаг останавливается, юрлицо остаётся в очереди
        except (EgrulError, store.StoreError):  # не нашли или кандидат с испорченным ИНН — связи нет
            return None
    found = store.find_org_by_name(con, holder.object_name, holder.object_country)
    if found:
        return found
    latin = None if _CYRILLIC.search(holder.object_name) else holder.object_name
    return store.upsert_org(con, store.Org(
        id=store.foreign_org_id(country=holder.object_country, name=holder.object_name), name=holder.object_name,
        name_en=latin, kind="foreign", country=holder.object_country))


def write(con: sqlite3.Connection, org_id: str, holders: list[Holder], source_id: int, resolve_ru,
          counts: dict[str, int]) -> int:
    """Утверждения одного документа из принятых записей (спецификация, 5.3); возвращает число записанных."""
    subject = store.ref("org", org_id)

    def claim(relation: str, obj: str, holder: Holder, share: float | None) -> int:
        return int(bool(store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=source_id,
                                        method="llm", quote=quote_ref(holder.quote), share_exact=share)))

    direct = [h for h in holders if h.role == "direct"]
    written = 0
    for h in direct:
        if h.object_type in ("state", "fund"):
            written += claim("chain_end", f"end:{h.object_type}", h, h.share)
        elif h.object_type == "company":
            target = _target(con, h, resolve_ru)
            if target is None:
                counts["unresolved"] += 1
            elif target != org_id:
                written += claim("owner", store.ref("org", target), h, h.share)
    persons = [h for h in direct if h.object_type == "person"]
    if persons:
        shares = [h.share for h in persons]
        total = sum(shares) if None not in shares else None
        written += claim("chain_end", "end:persons", persons[0], total if total is not None and total <= 100 else None)
    elif not direct:
        # конечный контроль — только без прямых акционеров и только физлица: компанию прямо над АО не ставим,
        # промежуточные звенья неизвестны
        ultimate = [h for h in holders if h.role == "ultimate"]
        people = [h for h in ultimate if h.object_type == "person"]
        if people:
            written += claim("chain_end", "end:persons", people[0], None)
        counts["ultimate_only"] += len(ultimate) - len(people)
    return written


def target_orgs(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """АО с концом ao_not_disclosed из реестра и без владельца из реестра; давно проверенные — первыми."""
    return con.execute(
        "SELECT DISTINCT o.id, o.name, o.inn, g.checked_at AS girbo_checked_at, g.period AS girbo_period FROM org o "
        "JOIN claim c ON c.subject = 'org:' || o.id AND c.relation = 'chain_end' AND c.object = ? "
        "JOIN source s ON s.id = c.source_id AND s.kind = 'registry' "
        "LEFT JOIN girbo_check g ON g.org_id = o.id "
        "WHERE o.kind = 'ru' AND NOT EXISTS (SELECT 1 FROM claim c2 JOIN source s2 ON s2.id = c2.source_id "
        "WHERE c2.subject = c.subject AND c2.relation = 'owner' AND s2.kind = 'registry') "
        "ORDER BY girbo_checked_at IS NOT NULL, girbo_checked_at, o.id", (TARGET_END,)).fetchall()


def _mark(con: sqlite3.Connection, org_id: str, period: int | None, outcome: str | None) -> None:
    """Юрлицо проверено. period или outcome None — прежнее значение остаётся (тот же период уже прочитан)."""
    with tx(con):
        con.execute(
            "INSERT INTO girbo_check(org_id, checked_at, period, outcome) VALUES (?, ?, ?, ?) ON CONFLICT(org_id) DO "
            "UPDATE SET checked_at = excluded.checked_at, period = COALESCE(excluded.period, girbo_check.period), "
            "outcome = COALESCE(excluded.outcome, girbo_check.outcome)",
            (org_id, clock.now_iso(), None if period is None else str(period), outcome))


def read_text(girbo, url: str, settings) -> tuple[str, bytes, int]:
    """Полный текст пояснений (слой + распознавание), байты PDF (для sha256 источника) и число распознанных страниц.
    На диск — только картинки во временном каталоге ocr."""
    pdf = girbo.download(url)
    texts, scanned = ocr.page_texts(pdf, max_pages=settings.girbo.max_pages, workers=settings.girbo.ocr_workers)
    return "\n".join(texts), pdf, scanned


def extract(llm, subject: str, text: str) -> list[Holder] | None:
    """Записи LLM по фрагментам документа; упоминаний владельцев нет — None (LLM не вызывается)."""
    part = fragments(text)
    return extract_shareholders(llm, subject=subject, text=part) if part else None


def _check(con, org, girbo, llm, settings, resolve_ru, counts: dict[str, int]) -> None:
    """Одно юрлицо; итог — в girbo_check.outcome и счётчиках. Сбой источника, распознавания или шлюза LLM —
    исключение: юрлицо не отмечается и попадёт в следующий запуск."""
    def done(outcome: str, period: int | None = None) -> None:
        counts[outcome] += 1
        _mark(con, org["id"], period, outcome)

    gid = girbo.org_id(org["inn"])
    if gid is None:
        return done("not_found")
    report = girbo.latest_report(gid)
    if report is None:
        return done("no_notes")
    if not usable(report.period, clock.today()):
        return done("stale")
    if org["girbo_period"] == str(report.period):
        counts["unchanged"] += 1
        return _mark(con, org["id"], report.period, None)
    if not report.has_notes:
        return done("no_notes", report.period)
    try:
        text, pdf, scanned = read_text(girbo, report.notes_url, settings)
    except ocr.TooLong:
        return done("too_long", report.period)
    counts["documents"] += 1
    counts["ocr_pages"] += scanned
    try:
        found = extract(llm, org["name"], text)
    except LlmBadOutput:  # ответ не по схеме — документ прочитан, как в gaps; сбой шлюза (LlmError) — выше, без отметки
        return done("bad_output", report.period)
    if found is None:
        return done("no_mentions", report.period)
    if not found:
        return done("no_holders", report.period)
    accepted = [h for h in found if accept(h, text)]
    counts["rejected"] += len(found) - len(accepted)
    written = 0
    if accepted:
        with tx(con):  # копии нет: в source — адрес PDF и sha256 его байтов
            source_id = store.add_source(con, url=report.notes_url, kind="company_report", publisher=PUBLISHER,
                                         content=pdf, published_at=report.period_end)
            written = write(con, org["id"], accepted, source_id, resolve_ru, counts)
    counts["claims"] += written
    _mark(con, org["id"], report.period, "claims" if written else "unwritten" if accepted else "rejected")


def run(con: sqlite3.Connection, girbo, llm, settings, *, resolve_ru=None) -> dict[str, int]:
    counts = dict.fromkeys(COUNTS, 0)
    cutoff = clock.days_ago_iso(settings.girbo.recheck_days)
    due = [o for o in target_orgs(con) if o["girbo_checked_at"] is None or o["girbo_checked_at"] < cutoff]
    for org in due[:settings.girbo.max_orgs]:
        counts["orgs"] += 1
        try:
            _check(con, org, girbo, llm, settings, resolve_ru, counts)
        except EgrulLimit:
            counts["stopped"] = 1  # юрлицо не отмечено — следующий запуск начнёт с него
            break
        except (GirboError, ocr.OcrError, LlmError, store.StoreError):
            counts["errors"] += 1  # сбой — не «пояснений нет»: юрлицо не отмечено, попадёт в следующий запуск
    return counts


def _shown(holder: Holder) -> str:
    """Название для вывода girbo-notes: физлицо и «компания» без признака юрлица (возможно, человек) не выводятся."""
    if holder.object_type == "person":
        return "физлица"
    name = holder.object_name
    if not name:
        return "-"
    has_form = org_query(name) != norm_name(name)  # российская ОПФ в названии
    return name if has_form or foreign_holder_is_org(name) else "(нет признака юрлица — не выводится)"


def describe(girbo, llm, settings, inn: str) -> list[str]:
    """Команда girbo-notes: что шаг увидит в пояснениях юрлица. В базу не пишет; текст документа и имена людей не
    выводятся."""
    gid = girbo.org_id(inn)
    if gid is None:
        return [f"{inn}: в ГИР БО не найдено"]
    report = girbo.latest_report(gid)
    if report is None:
        return [f"{inn}: организация {gid}, годовых отчётов нет"]
    fit = "годен" if usable(report.period, clock.today()) else "старше двух лет"
    lines = [f"{inn}: организация {gid}, период {report.period} ({fit}), "
             f"пояснения {'есть' if report.has_notes else 'нет'}"]
    if not report.has_notes:
        return lines
    try:
        text, _, scanned = read_text(girbo, report.notes_url, settings)
    except ocr.TooLong as exc:
        return lines + [f"не читается: {exc}"]
    part = fragments(text)
    lines.append(f"символов {len(text)}, распознано страниц {scanned}, фрагменты {len(part)} симв.")
    if not part:
        return lines + ["упоминаний владельцев нет — LLM не вызывается"]
    for h in extract_shareholders(llm, subject=f"ИНН {inn}", text=part):
        share = "-" if h.share is None else f"{h.share:g}%"
        verdict = "принято" if accept(h, text) else "отвергнуто"
        lines.append(f"{h.role} · {h.object_type} · {_shown(h)} · {h.object_country or '-'} · "
                     f"ИНН {quoted_inn(h) or '-'} · {share} · {verdict}")
    return lines
