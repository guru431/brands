"""Шаг girbo (этап 2Б): акционеры АО из пояснений к годовой отчётности в ГИР БО (спецификация 2026-10-11-brands-stage2b-
girbo). Текст пояснений, картинки страниц и копии не сохраняются: в пояснениях ФИО директоров и акционеров-физлиц."""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
import sys

from brands import clock, ocr, resolve, store
from brands.db import tx
from brands.evidence import names_in_full, normalize_text, quote_ref, verify_quote
from brands.llm import MAX_TEXT, Holder, LlmBadOutput, LlmError, extract_shareholders
from brands.norm import inn_ok, match_key, norm_name, org_query, searchable_name
from brands.persons import find_leaks, foreign_holder_is_org, is_individual
from brands.sources.egrul import EgrulError, EgrulLimit, EgrulServiceError
from brands.sources.girbo import PUBLISHER, GirboError, Report, usable

# Слова, рядом с которыми в пояснениях пишут о владельцах (спецификация, 4.3).
KEYWORDS = re.compile(r"\bакционер(?:а|ам|ами|ах|е|ов|ом|у|ы)?\b|участник|основн\w*\s+обществ|материнск|конечн\w*\s+контрол|бенефициар"
                      r"|связанн\w*\s+сторон|уставн\w*\s+капитал", re.IGNORECASE)
# Цитата с такими словами — о тех, кто ведёт реестр акционеров или проверяет отчётность, а не о владельцах.
NOT_OWNERS = re.compile(r"регистратор|реестродержател|держател\w*\s+реестра|ведени\w*\s+реестра"
                        r"|реестр[^.]{0,60}\sвед[еу]т|аудитор", re.IGNORECASE)
# Шапка таблицы владельцев перед строкой без этих слов («Петров П.П. 254 56,3380»): только слова о владельцах —
# «связанные стороны» и «уставный капитал» бывают шапкой таблицы дочерних обществ и сумм (решение владельца 2026-10-14).
HEADER_WORDS = re.compile(r"\bакционер(?:а|ам|ами|ах|е|ов|ом|у|ы)?\b|участник|основн\w*\s+обществ|материнск|конечн\w*\s+контрол|бенефициар",
                          re.IGNORECASE)
OTHER_TABLE = re.compile(r"поставщик\w*|покупател\w*|подрядчик\w*|дебитор\w*|кредитор\w*", re.IGNORECASE)
HEADER = 500  # символов нормализованного текста перед цитатой, где ищется шапка
# Строка о руководстве шапкой таблицы акционеров не оправдывается: «Генеральный директор — …» под ней не физлицо-владелец.
OFFICERS = re.compile(r"директор|руководител|бухгалтер|председател|правлени|наблюдательн", re.IGNORECASE)
WINDOW = 1500
SEP = "\n…\n"  # между окнами фрагментов
# Частей фрагментов по MAX_TEXT, которые читает LLM: владелец бывает назван в конце длинных пояснений, а слово
# «акционер» — уже в учётной политике (АО «Система Финанс», 2025; решение владельца 2026-10-15).
MAX_PARTS = 3
ATTEMPTS = 3  # вопросов LLM по части, пока ни одна из названных записей не принята
MAX_FAILURES = 3  # сбоев чтения подряд, после которых юрлицо откладывается на recheck_days
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*|percent\b)", re.I)
_SHARES_COUNT = re.compile(r"\d+(?:[.,]\d+)?\s+(?:\w+\s+){0,2}акци(?:я|и|й)\b", re.I)
_TEN_DIGITS = re.compile(r"(?<!\d)\d{10}(?!\d)")
_DATE = r"\d{1,2}[.\s]+\d{1,2}[.\s]+\d{4}"
_AS_OF = re.compile(rf"по\s+состоянию\s+на\s+({_DATE})", re.IGNORECASE)
_PERIOD = re.compile(rf"\bс\s+({_DATE})\s*(?:г(?:ода|\.)?)?\s*по\s+({_DATE})", re.IGNORECASE)
TARGET_END = "end:ao_not_disclosed"
COUNTS = ("orgs", "documents", "ocr_pages", "truncated", "claims", "rejected", "unresolved", "ultimate_only",
          "not_found", "no_notes", "stale", "too_long", "no_mentions", "no_holders", "bad_output", "unchanged",
          "errors", "unreadable", "failed", "stopped")


def fragments(text: str) -> str:
    """Окна ±WINDOW вокруг упоминаний владельцев, пересекающиеся склеены, по порядку документа; упоминаний нет —
    пустая строка (LLM не вызывается). LLM читает их частями (parts): вызов видит первые MAX_TEXT символов."""
    spans: list[list[int]] = []
    for m in KEYWORDS.finditer(text):
        start, end = max(0, m.start() - WINDOW), min(len(text), m.end() + WINDOW)
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return SEP.join(text[s:e] for s, e in spans)


def parts(part: str) -> list[str]:
    """Фрагменты частями не длиннее MAX_TEXT, по порядку документа: окна целиком, окно длиннее части режется."""
    out: list[str] = []
    for window in part.split(SEP):
        for piece in (window[i:i + MAX_TEXT] for i in range(0, len(window), MAX_TEXT)):
            if out and len(out[-1]) + len(SEP) + len(piece) <= MAX_TEXT:
                out[-1] += SEP + piece
            else:
                out.append(piece)
    return out


def _russian(holder: Holder) -> bool:
    """Российская компания: страна RU или страна не названа, а название кириллицей."""
    return holder.object_country == "RU" or (holder.object_country is None
                                             and bool(_CYRILLIC.search(holder.object_name)))


def _has_form(name: str) -> bool:
    """В названии есть российская ОПФ (ООО, АО, «акционерное общество» …)."""
    return org_query(name) != norm_name(name)


def _same_name(a: str, b: str) -> bool:
    """Одно название, как бы ни была записана ОПФ: «АО "НАРТ ИНВЕСТ"» и «Акционерное общество «Нарт Инвест»»."""
    return match_key(org_query(a)) == match_key(org_query(b))


def _date(value: str) -> dt.date | None:
    try:
        day, month, year = map(int, re.findall(r"\d+", value))
        return dt.date(year, month, day)
    except ValueError:  # ошибка распознавания даты не доказывает, что владелец прежний
        return None


def _current_period(quote: str, before: str, as_of: str | None) -> bool:
    """Период конкретного вхождения цитаты."""
    if as_of is None:
        return True
    cutoff = dt.date.fromisoformat(as_of)
    # При повторе строки в сравнительных таблицах берём ближайшую датировку её шапки.
    # Период самой строки проверяем отдельно (владение могло уже закончиться).
    periods = [(start, end) for match in _PERIOD.finditer(quote)
               if (start := _date(match[1])) and (end := _date(match[2]))]
    if periods and not any(start <= cutoff <= end for start, end in periods):
        return False
    dates = [(m.start(), date == cutoff) for m in _AS_OF.finditer(quote) if (date := _date(m[1]))]
    if dates:
        return dates[-1][1]
    if not HEADER_WORDS.search(before + quote):
        return True
    dates = [(m.start(), date == cutoff) for m in _AS_OF.finditer(before) if (date := _date(m[1]))]
    dates.extend((m.start(), start <= cutoff <= end) for m in _PERIOD.finditer(before)
                 if (start := _date(m[1])) and (end := _date(m[2])))
    return not dates or max(dates)[1]


def accept(holder: Holder, text: str, *, as_of: str | None = None) -> bool:
    """Правила приёма (спецификация, 5.2). Цитата — в полном тексте документа; субъект она называть не обязана:
    документ найден по ИНН, а компания зовёт себя в нём «Общество». Цитата говорит о владельцах (слово из KEYWORDS
    в ней или в шапке таблицы перед ней — _about_owners) и не говорит о регистраторе или аудиторе: иначе «Генеральный директор — …» стал бы концом «физлица», а
    «Аудитор Общества — ООО …» — владельцем. У компании название стоит в цитате целиком (одно общее слово с чужим
    названием не в счёт) и несёт признак юрлица — российскую ОПФ или иностранную форму: без него это может быть
    человек, которого LLM назвала компанией («Иванов Б.В.»)."""
    if is_individual(holder.object_name) or find_leaks([holder.object_name or ""]):
        return False
    if not verify_quote(holder.quote, text) or not _about_owners(holder.quote, text, as_of):
        return False
    if holder.object_type != "company":
        return True
    if not names_in_full(holder.quote, [holder.object_name]):
        return False
    return _has_form(holder.object_name) if _russian(holder) else foreign_holder_is_org(holder.object_name)


def _about_owners(quote: str, text: str, as_of: str | None) -> bool:
    """Цитата говорит о владельцах: слово из KEYWORDS в ней самой — или, у строки таблицы, слово из HEADER_WORDS в шапке
    не дальше HEADER символов перед ней. Регистратор и аудитор запрещены и в цитате, и в этом окне; строка о директоре
    или правлении без слова о владельцах не принимается."""
    said = normalize_text(quote)
    if NOT_OWNERS.search(said) or OTHER_TABLE.search(said):
        return False
    own_words = KEYWORDS.search(said)
    if not own_words and OFFICERS.search(said):
        return False
    full = normalize_text(text)
    at = full.find(said)
    while at >= 0:
        window = full[max(0, at - HEADER):at]
        headers = list(HEADER_WORDS.finditer(window))
        exclusions = list(OTHER_TABLE.finditer(window))
        under_owner_header = bool(headers) and (not exclusions or headers[-1].start() > exclusions[-1].start())
        if ((own_words or under_owner_header and not NOT_OWNERS.search(window))
                and _current_period(said, window, as_of)):
            return True
        at = full.find(said, at + 1)
    return False


def quoted_inn(holder: Holder) -> str | None:
    """ИНН из ответа LLM — только если ему можно верить: он есть в цитате (иначе модель могла его придумать), других
    10-значных чисел в ней нет (иначе это может быть ИНН регистратора из соседнего предложения) и контрольная цифра
    верна (ошибка распознавания в одной цифре дала бы несуществующее юрлицо)."""
    inn = holder.object_inn
    if not inn or set(_TEN_DIGITS.findall(holder.quote)) != {inn}:
        return None
    return inn if inn_ok(inn) else None


def quoted_share(holder: Holder) -> float | None:
    """Доля из ответа LLM — только если это число есть в цитате, как ИНН; иначе звено пишется без доли."""
    percentages = {float(n.replace(",", ".")) for n in _PERCENT.findall(holder.quote)}
    if percentages:
        return holder.share if percentages == {holder.share} else None
    numbers = {float(n.replace(",", ".")) for n in _NUMBER.findall(_SHARES_COUNT.sub("", holder.quote))}
    return holder.share if holder.share in numbers else None


def _target(con: sqlite3.Connection, holder: Holder, resolve_ru) -> str | None:
    """id юрлица-акционера: российское — по ИНН из цитаты или точным совпадением в ЕГРЮЛ, иностранное — по названию.
    Сбой ЕГРЮЛ (EgrulError, капча — EgrulLimit) идёт выше: это не «юрлицо не нашлось»."""
    if _russian(holder):
        inn = quoted_inn(holder)
        known = con.execute("SELECT name FROM org WHERE id = ?", (f"ru:{inn}",)).fetchone() if inn else None
        if inn and known is None:
            # название — ИНН, как в owners.apply_card: текст из ответа LLM в org.name не идёт, настоящее название
            # принесёт выписка (ночной шаг owners)
            return store.upsert_org(con, store.Org(id=store.ru_org_id(inn), name=inn, kind="ru", country="RU", inn=inn))
        if inn and (known["name"] == inn or _same_name(known["name"], holder.object_name)):
            return f"ru:{inn}"
        # ИНН нет — или под ним в базе юрлицо с другим названием: тогда ИНН в цитате не акционера. Ищем по названию
        try:
            return resolve_ru(searchable_name(holder.object_name, holder.quote)) if resolve_ru else None
        except store.StoreError:  # кандидат с испорченным ИНН — связи нет
            return None
    matches = store.foreign_org_matches(con, holder.object_name, holder.object_country)
    if matches:
        return matches[0] if len(matches) == 1 else None
    latin = None if _CYRILLIC.search(holder.object_name) else holder.object_name
    return store.upsert_org(con, store.Org(
        id=store.foreign_org_id(country=holder.object_country, name=holder.object_name), name=holder.object_name,
        name_en=latin, kind="foreign", country=holder.object_country))


def chain_ends(holders: list[Holder]) -> list[tuple[str, Holder, float | None]]:
    """Концы цепочки из принятых записей (спецификация, 5.3): код, запись с цитатой, доля. Прямые акционеры —
    государство, фонды, физлица — дают по одному концу на вид; доля — сумма, если она известна у всех. Конечный
    контроль — только без прямых акционеров и только физлица: компанию прямо над АО не ставим, промежуточные звенья
    неизвестны. По этим же правилам звено сверяет перепроверка по жалобе (recheck)."""
    direct = [h for h in holders if h.role == "direct"]
    ends = []
    for kind, code in (("state", "state"), ("fund", "fund"), ("person", "persons")):
        group = [h for h in direct if h.object_type == kind]
        if group:
            shares = [quoted_share(h) for h in group]
            total = round(sum(shares), 4) if None not in shares else None
            ends.append((code, group[0], total if total is not None and total <= 100 else None))
    people = [h for h in holders if h.role == "ultimate" and h.object_type == "person"]
    if not direct and people:
        ends.append(("persons", people[0], None))
    return ends


def write(con: sqlite3.Connection, org_id: str, holders: list[Holder], source_id: int, resolve_ru,
          counts: dict[str, int], stated: dict | None = None) -> int:
    """Утверждения одного документа из принятых записей (спецификация, 5.3); возвращает число записанных. stated —
    что утверждает чтение (store.reread): (субъект, отношение, объект) → доля."""
    subject = store.ref("org", org_id)

    def claim(relation: str, obj: str, holder: Holder, share: float | None) -> int:
        if stated is not None:
            stated[(subject, relation, obj)] = share
        return int(bool(store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=source_id,
                                        method="llm", quote=quote_ref(holder.quote), share_exact=share)))

    direct = [h for h in holders if h.role == "direct"]
    written = 0
    companies = {}
    for h in direct:
        if h.object_type == "company":
            target = _target(con, h, resolve_ru)
            if target is None:
                counts["unresolved"] += 1
            elif target != org_id:
                companies.setdefault(target, []).append(h)
    for target, mentions in companies.items():
        share = store.document_share(map(quoted_share, mentions))
        best = next((h for h in mentions if quoted_share(h) == share), mentions[0])
        written += claim("owner", store.ref("org", target), best, share)
    for code, h, share in chain_ends(holders):
        written += claim("chain_end", f"end:{code}", h, share)
    if not direct:
        counts["ultimate_only"] += sum(1 for h in holders if h.role == "ultimate" and h.object_type != "person")
    return written


def resolve_targets(con: sqlite3.Connection, holders: list[Holder], resolve_ru) -> dict[str, str | None]:
    targets = {}
    if resolve_ru is None:
        return targets
    for holder in holders:
        if holder.role != "direct" or holder.object_type != "company" or not _russian(holder):
            continue
        inn = quoted_inn(holder)
        known = con.execute("SELECT name FROM org WHERE id = ?", (f"ru:{inn}",)).fetchone() if inn else None
        if inn and (not known or known["name"] == inn or _same_name(known["name"], holder.object_name)):
            continue
        name = searchable_name(holder.object_name, holder.quote)
        if name not in targets:
            try:
                targets[name] = resolve_ru(name)
            except store.StoreError:
                targets[name] = None
    return targets


def target_orgs(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """АО с действующим концом ao_not_disclosed из реестра и без действующего владельца из реестра — по
    resolve.live_claims, как в сборке: владелец из старой выписки АО из очереди не убирает. Давно проверенные —
    первыми."""
    registry = [c for c in resolve.live_claims(con) if c["source_kind"] == "registry"]
    owned = {c["subject"] for c in registry if c["relation"] == "owner"}
    closed = {c["subject"] for c in registry if c["relation"] == "chain_end" and c["object"] == TARGET_END} - owned
    return [o for o in con.execute(
        "SELECT o.id, o.name, o.inn, g.checked_at AS girbo_checked_at, g.period AS girbo_period, "
        "g.correction_id AS girbo_correction_id, g.failures AS girbo_failures FROM org o "
        "LEFT JOIN girbo_check g ON g.org_id = o.id WHERE o.kind = 'ru' "
        "ORDER BY girbo_checked_at IS NOT NULL, girbo_checked_at, o.id") if f"org:{o['id']}" in closed]


def _mark(con: sqlite3.Connection, org_id: str, report: Report | None, outcome: str | None) -> None:
    """Юрлицо проверено, серия сбоев кончилась. report — прочитанный отчёт: пока период и корректировка те же,
    документ не скачивается заново; None — отчёта нет или он не прочитан, прежние остаются. outcome None — прежний
    итог остаётся (тот же отчёт уже прочитан)."""
    period, correction = (str(report.period), str(report.correction_id)) if report else (None, None)
    with tx(con):
        con.execute(
            "INSERT INTO girbo_check(org_id, checked_at, period, correction_id, outcome) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(org_id) DO UPDATE SET checked_at = excluded.checked_at, "
            "period = COALESCE(excluded.period, girbo_check.period), "
            "correction_id = COALESCE(excluded.correction_id, girbo_check.correction_id), "
            "outcome = COALESCE(excluded.outcome, girbo_check.outcome), failures = 0, error = NULL",
            (org_id, clock.now_iso(), period, correction, outcome))


def _failed(con: sqlite3.Connection, org: sqlite3.Row, exc: Exception, counts: dict[str, int]) -> None:
    """Сбой чтения: какое юрлицо и почему — в журнал и в girbo_check. Текст ошибки пишется только у источника и
    распознавания: в сообщении шлюза LLM бывает ответ модели, а в нём — имена людей. До MAX_FAILURES сбоев подряд
    юрлицо не отмечается и попадёт в следующий запуск; дальше оно откладывается на recheck_days с итогом failed —
    иначе один нечитаемый документ скачивался бы и распознавался каждую неделю. Сбой источника, ЕГРЮЛ или шлюза
    считается в errors: по ним цикл заводит проблему «источник неделю отдаёт ошибки». Документ, который не читается
    (OcrError: PDF битый или обрезан в самом ГИР БО, страница не распозналась), — в unreadable: источник при этом
    доступен, а один такой PDF до отказа держал эту проблему (2026-10-25)."""
    name = type(exc).__name__
    detail = f"{name}: {exc}"[:200] if isinstance(exc, (GirboError, ocr.OcrError)) else name
    print(f"girbo: {org['id']}: {detail}", file=sys.stderr)
    failures = (org["girbo_failures"] or 0) + 1
    gave_up = failures >= MAX_FAILURES
    counts["failed"] += gave_up
    if isinstance(exc, ocr.OcrError):
        counts["unreadable"] += not gave_up
    else:
        counts["errors"] += 1
    with tx(con):
        con.execute(
            "INSERT INTO girbo_check(org_id, checked_at, outcome, failures, error) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(org_id) DO UPDATE SET checked_at = COALESCE(excluded.checked_at, girbo_check.checked_at), "
            "outcome = COALESCE(excluded.outcome, girbo_check.outcome), failures = excluded.failures, "
            "error = excluded.error",
            (org["id"], clock.now_iso() if gave_up else None, "failed" if gave_up else None, failures, detail))


def _retire(con: sqlite3.Connection, org_id: str, report: Report) -> None:
    """Свежие пояснения приняты, но звеньев не дали (акционер не нашёлся в ЕГРЮЛ, назван только конечный
    владелец-компания): они называют других, и звенья из прежних пояснений больше не публикуются — АО возвращается
    к концу из реестра. Отметка — строка claim_check «опровергнуто», как при перепроверке по жалобе. Документ без
    принятых записей (rejected, no_holders) прежний снимок не трогает (спецификация, 6.1)."""
    former = con.execute(
        "SELECT c.id FROM claim c JOIN source s ON s.id = c.source_id WHERE c.subject = ? AND s.publisher = ? "
        "AND s.url != ?", (store.ref("org", org_id), PUBLISHER, report.notes_url)).fetchall()
    detail = f"пояснения ГИР БО за {report.period} год называют других владельцев"
    with tx(con):
        con.executemany("INSERT INTO claim_check(claim_id, checked_at, result, detail) VALUES (?, ?, 'refuted', ?)",
                        [(row["id"], clock.now_iso(), detail) for row in former])


def read_text(girbo, url: str, settings) -> tuple[str, bytes, int]:
    """Полный текст пояснений (слой + распознавание), байты PDF (для sha256 источника) и число распознанных страниц.
    На диск — только картинки во временном каталоге ocr."""
    pdf = girbo.download(url)
    texts, scanned = ocr.page_texts(pdf, max_pages=settings.girbo.max_pages, workers=settings.girbo.ocr_workers)
    return "\n".join(texts), pdf, scanned


def extract(llm, subject: str, text: str, *, as_of: str | None = None) -> list[Holder] | None:
    """Записи LLM по фрагментам документа — по первым MAX_PARTS частям, вместе; упоминаний владельцев нет — None (LLM
    не вызывается). Так же читает документ перепроверка (recheck). LLM строку таблицы то цитирует дословно, то склеивает
    через «…» — такая цитата проверку не проходит: если из названных по части записей не принята ни одна, вопрос по
    ней повторяется, всего до ATTEMPTS (как gaps.extract)."""
    part = fragments(text)
    if not part:
        return None
    found: list[Holder] = []
    for chunk in parts(part)[:MAX_PARTS]:
        for _ in range(ATTEMPTS):
            answer = extract_shareholders(llm, subject=subject, text=chunk)
            if not answer or any(accept(h, text, as_of=as_of) for h in answer):
                break
        found += [h for h in answer if h not in found]  # одна строка в двух частях не удваивает долю
    return found


def _check(con, org, girbo, llm, settings, resolve_ru, counts: dict[str, int]) -> None:
    """Одно юрлицо; итог — в girbo_check.outcome и счётчиках. Сбой источника, распознавания, ЕГРЮЛ или шлюза LLM —
    исключение: что с ним делать, решает run (_failed)."""
    def done(outcome: str, report: Report | None = None) -> None:
        counts[outcome] += 1
        _mark(con, org["id"], report, outcome)

    gid = girbo.org_id(org["inn"])
    if gid is None:
        return done("not_found")
    report = girbo.latest_report(gid)
    if report is None:
        return done("no_notes")
    if not usable(report.period, clock.today()):
        return done("stale")
    # позже поданная корректировка того же года — другой документ: сравнивается пара
    if (org["girbo_period"], org["girbo_correction_id"]) == (str(report.period), str(report.correction_id)):
        counts["unchanged"] += 1
        return _mark(con, org["id"], report, None)
    if not report.has_notes:
        return done("no_notes", report)
    try:
        text, pdf, scanned = read_text(girbo, report.notes_url, settings)
    except ocr.TooLong:
        return done("too_long", report)
    counts["documents"] += 1
    counts["ocr_pages"] += scanned
    counts["truncated"] += int(len(parts(fragments(text))) > MAX_PARTS)  # LLM прочтёт не всё: абзац мог не попасть
    try:
        found = extract(llm, org["name"], text, as_of=report.period_end)
    except LlmBadOutput:
        # ответ не по схеме (или обрезан по max_tokens) — отметка без отчёта: документ перечитается через
        # recheck_days, как в gaps, а не через год; сбой шлюза (LlmError) идёт выше
        return done("bad_output")
    if found is None:
        return done("no_mentions", report)
    if not found:
        return done("no_holders", report)
    accepted = [h for h in found if accept(h, text, as_of=report.period_end)]
    counts["rejected"] += len(found) - len(accepted)
    written, linked = 0, False
    if accepted:
        # копии нет: в source — адрес PDF и sha256 его байтов; тот же документ прежние опровержения не снимает,
        # если чтение не повторило утверждение с той же долей (store.reread)
        ru_targets = resolve_targets(con, accepted, resolve_ru)
        with tx(con), store.reread(con, report.notes_url, pdf) as stated:
            source_id = store.add_source(con, url=report.notes_url, kind="company_report", publisher=PUBLISHER,
                                         content=pdf, published_at=report.period_end)
            written = write(con, org["id"], accepted, source_id, ru_targets.get, counts, stated)
        # перечитанный документ (строку girbo_check удалили) находит прежние звенья снова: add_claim их не дублирует,
        # но звенья у документа есть
        linked = bool(written) or con.execute("SELECT 1 FROM claim WHERE subject = ? AND source_id = ?",
                                              (store.ref("org", org["id"]), source_id)).fetchone() is not None
    counts["claims"] += written
    if accepted and not linked and len(parts(fragments(text))) <= MAX_PARTS:
        _retire(con, org["id"], report)
    _mark(con, org["id"], report, "claims" if linked else "unwritten" if accepted else "rejected")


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
        except EgrulServiceError:
            counts["errors"] += 1  # недоступность ФНС не входит в серию сбоев чтения документа
        except (GirboError, ocr.OcrError, LlmError, EgrulError, store.StoreError) as exc:
            _failed(con, org, exc, counts)  # сбой — не «пояснений нет»
    return counts


def _shown(holder: Holder, accepted: bool) -> str:
    """Название для вывода girbo-notes: физлицо и отвергнутая «компания» (возможно, человек) не выводятся."""
    if holder.object_type == "person":
        return "физлица"
    return (holder.object_name or "-") if accepted else "(отвергнуто — название не выводится)"


def describe(girbo, llm, settings, inn: str, name: str | None = None) -> list[str]:
    """Команда girbo-notes: что шаг увидит в пояснениях юрлица. В базу не пишет; текст документа и имена людей не
    выводятся. name — название юрлица из базы: его шаг называет LLM субъектом."""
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
    count = len(parts(part)) if part else 0
    cut = f" — LLM читает первые {MAX_PARTS}" if count > MAX_PARTS else ""
    lines.append(f"символов {len(text)}, распознано страниц {scanned}, фрагменты {len(part)} симв., "
                 f"частей {count}{cut}")
    if not part:
        return lines + ["упоминаний владельцев нет — LLM не вызывается"]
    for h in extract(llm, name or f"ИНН {inn}", text, as_of=report.period_end) or ():
        accepted = accept(h, text, as_of=report.period_end)
        share = quoted_share(h)
        lines.append(f"{h.role} · {h.object_type} · {_shown(h, accepted)} · {h.object_country or '-'} · "
                     f"ИНН {quoted_inn(h) or '-'} · {'-' if share is None else f'{share:g}%'} · "
                     f"{'принято' if accepted else 'отвергнуто'}")
    return lines
