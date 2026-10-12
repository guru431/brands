"""Шаг girbo (этап 2Б): акционеры АО из пояснений к годовой отчётности в ГИР БО (спецификация 2026-10-11-brands-stage2b-
girbo). Текст пояснений, картинки страниц и копии не сохраняются: в пояснениях ФИО директоров и акционеров-физлиц."""
from __future__ import annotations

import re
import sqlite3

from brands import store
from brands.evidence import quote_ref, verify_quote
from brands.llm import MAX_TEXT, Holder
from brands.persons import foreign_holder_is_org
from brands.sources.egrul import EgrulError, EgrulLimit

# Слова, рядом с которыми в пояснениях пишут о владельцах (спецификация, 4.3).
KEYWORDS = re.compile(r"акционер|участник|основн\w*\s+обществ|материнск|конечн\w*\s+контрол|бенефициар"
                      r"|связанн\w*\s+сторон|уставн\w*\s+капитал", re.IGNORECASE)
WINDOW = 1500
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)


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
