"""Шаг 6. Пробелы: владельцы концов цепочек со страниц из config/owner-pages.toml (прямое чтение, LLM с проверкой
цитат). Поисковиками конвейер не пользуется — адреса подобраны вручную (спецификация 2026-10-09, без поисковиков)."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import sqlite3
from dataclasses import replace

from brands import clock, pagetext, resolve, store
from brands.db import tx
from brands.evidence import (mention_tokens, mentions_any, names_every_word, names_in_full, normalize_text,
                             quote_ref, registrable_domain, verify_quote)
from brands.http import FetchError, RobotsDenied
from brands.llm import MAX_TEXT, ExtractedClaim, LlmBadOutput, LlmError, extract_ownership
from brands.norm import org_forms, searchable_name
from brands.owner_pages import OwnerPage, by_org
from brands.persons import find_leaks, foreign_holder_is_org, is_individual
from brands.sources.egrul import EgrulError, EgrulLimit

GAP_ENDS = ("end:foreign_untraced", "end:ao_not_disclosed", "end:not_researched")
RECHECK_DAYS = 30
ATTEMPTS = 3  # вопросов LLM по одной странице, пока ни одно из названных ею утверждений не принято
# Страница проверки браузера Cloudflare вместо содержимого: сайт не пускает робота.
_CLOUDFLARE = (b"challenge-platform", b"cf-chl", b"cf_chl_opt")


class PageError(RuntimeError):
    """Страница не получена или не разобрана; адрес и причина — в сообщении."""


class TextFromMissing(PageError):
    """В документе нет строки text_from: документ заменили или сменилась вёрстка — запись owner-pages пора обновить."""


# Итоги чтения страницы (owner_page_check.outcome) и их подписи для очереди owner-pages-queue.
OUTCOMES = {"claims": "записаны утверждения", "no_claims": "прочитана, утверждений не принято",
            "blocked": "запрет robots.txt", "error": "ошибка чтения", "unmentioned": "нет названия юрлица",
            "llm_error": "ошибка LLM", "text_from": "нет строки text_from"}
_WITHDRAWAL = re.compile(r"перестал\w*\s+владеть|больше\s+не\s+(?:владеет|является\s+владельцем)"
                         r"|no longer owns|ceased to own", re.IGNORECASE)
_CLAUSES = re.compile(r"[;\n]+|(?<=[.!?])\s+(?=[А-ЯЁA-Z])|,?\s+(?i:но|зато|but|however)\s+")
_DATED_OWNERSHIP = re.compile(r"\b(?:с|до|после|from|since|until|effective)\s+(?:\w+\s+){0,2}$", re.I)


def effective_date(claim: ExtractedClaim) -> str | None:
    if not claim.date:
        return None
    try:
        day = dt.date.fromisoformat(claim.date)
    except ValueError:
        return None
    for form in (day.isoformat(), f"{day.day:02}.{day.month:02}.{day.year}", f"{day.day}.{day.month}.{day.year}"):
        for match in re.finditer(r"(?<!\d)" + re.escape(form) + r"(?!\d)", claim.quote):
            if _DATED_OWNERSHIP.search(claim.quote[:match.start()]):
                return day.isoformat()
    return None


def _challenge(body: bytes) -> str:
    return " — проверка браузера Cloudflare" if any(mark in body[:20000] for mark in _CLOUDFLARE) else ""


def _from_line(url: str, text: str, start: str) -> str:
    """Место в длинном документе: текст с первой строки, где есть start (регистр, кавычки и пробелы не важны), до
    конца; LLM видит из него первые MAX_TEXT символов, остаток считает truncated. Строки нет — документ заменили:
    ошибка, а не страница без утверждений."""
    want = normalize_text(start)
    lines = text.split("\n")
    first = next((i for i, line in enumerate(lines) if want in normalize_text(line)), None)
    if first is None:
        raise TextFromMissing(f"{url}: в тексте нет строки text_from {start!r}")
    return "\n".join(lines[first:])


def page_text(http, url: str, pdf_pages: str | None = None, text_from: str | None = None) -> str:
    """Текст страницы напрямую, без дискового кеша (на странице могут быть ФИО). robots.txt — RobotsDenied."""
    try:
        fetched = http.get(url)
    except RobotsDenied:
        raise
    except FetchError as exc:  # 503 после повторов — так Cloudflare отдаёт режим «I'm Under Attack»
        raise PageError(str(exc) + _challenge(exc.body)) from exc
    if fetched.status != 200 or _challenge(fetched.content):
        raise PageError(f"{url}: HTTP {fetched.status}" + _challenge(fetched.content))
    try:
        text = pagetext.text_of(fetched.content, fetched.content_type, pdf_pages=pdf_pages)
    except pagetext.PageTextError as exc:
        raise PageError(f"{url}: {exc}") from exc
    return _from_line(url, text, text_from) if text_from else text


def gap_orgs(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """Юрлица с оборванной цепочкой (действующий конец из GAP_ENDS) без действующего владельца из реестра — по
    resolve.live_claims, как в сборке: владелец из старой выписки юрлицо из очереди не убирает. Давно проверенные —
    первыми."""
    claims = resolve.live_claims(con)
    owned = {c["subject"] for c in claims if c["relation"] == "owner" and c["source_kind"] == "registry"}
    broken = {c["subject"] for c in claims if c["relation"] == "chain_end" and c["object"] in GAP_ENDS} - owned
    return [o for o in con.execute("SELECT * FROM org ORDER BY gaps_checked_at IS NOT NULL, gaps_checked_at, id")
            if f"org:{o['id']}" in broken]


def by_group(claim: ExtractedClaim, page: OwnerPage) -> ExtractedClaim:
    """Страница — список дочерних компаний из отчёта группы (subsidiary_of): строка списка владельца не называет,
    им записывается группа из файла. Только если и LLM поняла владельцем её же — общее значимое слово в названиях
    («Coca-Cola HBC Group» и «Coca-Cola HBC AG»); утверждение о другом владельце идёт по обычным правилам."""
    if not page.subsidiary_of or claim.relation != "owner" or claim.object_type != "company":
        return claim
    name, country = page.subsidiary_of
    if not set(mention_tokens(name)) & set(mention_tokens(claim.object_name)):
        return claim
    return replace(claim, object_name=name, object_country=country)


_LISTING = re.compile(r"\b(?:бирж\w*|торгу\w*|обраща\w*|листинг\w*|listed|exchange|ticker|ipo|lse|moex|nyse|nasdaq)\b", re.I)
_MARKERS = {
    "state": re.compile(r"\b(?:государств\w*|рф|росимуществ\w*|муницип\w*|state-owned|government)\b", re.I),
    "fund": re.compile(r"\b(?:\w*пиф|паев\w*|фонд\w*|fund)\b", re.I),
}


def _is_ru(claim: ExtractedClaim) -> bool:
    if claim.object_country:
        return claim.object_country == "RU"
    if org_forms(claim.object_name):
        return True
    return bool(re.search("[а-яё]", claim.object_name, re.I)) and not foreign_holder_is_org(claim.object_name)


def accept(claim: ExtractedClaim, text: str, subject_names: list[str], *, own_site: bool = False,
           group: str | None = None) -> bool:
    """Правила приёма утверждения LLM (цитата, физлица, признак юрлица); те же — при перепроверке (recheck).
    own_site — страница на собственном сайте юрлица: его называет сам сайт, цитата может его не называть.
    group — группа, чей отчёт перечисляет юрлицо среди дочерних (после by_group): владельца называет сам документ,
    цитата — строка списка — может его не называть."""
    if claim.object_type == "person" or is_individual(claim.object_name) or find_leaks([claim.object_name]):
        return False
    if claim.relation != "listed" and claim.object_type == "company" and not claim.object_name:
        return False
    if claim.relation != "listed" and claim.object_type == "company" and claim.object_name != group:
        if _is_ru(claim):
            marker = r"\b(?:компани[яиюе]|групп[ауые])\s+[«\"]?" if own_site else r"\bкомпани[яиюе]\s+[«\"]?"
            if not org_forms(claim.object_name) and not re.search(marker + re.escape(claim.object_name), claim.quote, re.I):
                return False
        elif not foreign_holder_is_org(claim.object_name):
            return False
    percentage = r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*|percent\b)"
    if claim.share is not None:
        clauses = _CLAUSES.split(claim.quote)
        if claim.object_type == "company" and claim.object_name != group:
            clauses = [part for part in clauses if names_every_word(part, claim.object_name)]
        shares = {float(n.replace(",", ".")) for part in clauses
                  for n in re.findall(percentage, part, re.IGNORECASE)}
        if len(shares) != 1 or not store.same_share(next(iter(shares)), claim.share):
            return False
    elif claim.relation == "owner" and re.search(percentage, claim.quote, re.IGNORECASE):
        return False
    if own_site:
        if not verify_quote(claim.quote, text):
            return False
    elif not any(verify_quote(claim.quote, text, mentions=[n]) for n in subject_names):
        return False
    if claim.relation == "listed":  # биржа материнской компании не переходит к дочке с общим словом в названии
        return (names_in_full(claim.quote, subject_names) and bool(_LISTING.search(claim.quote))
                and not _WITHDRAWAL.search(claim.quote))
    if claim.relation == "owner_ended":
        return (claim.object_type == "company" and bool(_WITHDRAWAL.search(claim.quote))
                and names_in_full(claim.quote, subject_names) and names_in_full(claim.quote, [claim.object_name]))
    if claim.relation == "owner" and claim.object_type == "company":
        if any(_WITHDRAWAL.search(part) and names_every_word(part, claim.object_name)
               for part in _CLAUSES.split(claim.quote)):
            return False
        if group and claim.object_name == group:
            return True
        return bool(claim.object_name) and names_every_word(claim.quote, claim.object_name)
    marker = _MARKERS.get(claim.object_type)
    return bool(marker and marker.search(claim.quote) and not _WITHDRAWAL.search(claim.quote))


def extract(llm, org: sqlite3.Row, page: OwnerPage, text: str, names: list[str]) -> tuple[list[ExtractedClaim], int]:
    """Принятые утверждения страницы и число отвергнутых; так же читает страницу перепроверка (recheck). LLM
    недетерминирована: одну и ту же строку таблицы она то цитирует дословно, то пересказывает с пропуском, а пересказ
    проверку цитаты не проходит. Если из названных утверждений не принято ни одно — вопрос повторяется, всего до
    ATTEMPTS; утверждений нет вовсе — повторять нечего."""
    group = page.subsidiary_of[0] if page.subsidiary_of else None
    for _ in range(ATTEMPTS):
        extracted = [by_group(c, page) for c in
                     extract_ownership(llm, subject=org["name_en"] or org["name"], text=text)]
        accepted = [replace(c, date=effective_date(c)) for c in extracted
                    if accept(c, text, names, own_site=page.own_site, group=group)]
        if accepted or not extracted:
            break
    return accepted, len(extracted) - len(accepted)


def _write(con: sqlite3.Connection, org: sqlite3.Row, claim: ExtractedClaim, source_id: int, ru_target: str | None,
           stated: dict, companies: dict) -> bool:
    """stated — что утверждает чтение (store.reread): (субъект, отношение, объект) → доля."""
    subject, ref = store.ref("org", org["id"]), quote_ref(claim.quote)
    if claim.relation == "listed":
        stated[(subject, "chain_end", "end:public_company")] = None
        return bool(store.add_claim(con, subject=subject, relation="chain_end", obj="end:public_company",
                                    source_id=source_id, method="llm", quote=ref))
    if claim.object_type in ("state", "fund"):
        stated[(subject, "chain_end", f"end:{claim.object_type}")] = claim.share
        return bool(store.add_claim(con, subject=subject, relation="chain_end", obj=f"end:{claim.object_type}",
                                    source_id=source_id, method="llm", quote=ref, share_exact=claim.share))
    if _is_ru(claim):
        target = ru_target
    else:
        matches = store.foreign_org_matches(con, claim.object_name, claim.object_country)
        if len(matches) > 1:
            return False
        if matches:
            target = matches[0]
        elif claim.relation == "owner_ended":
            return False
        else:
            target = store.upsert_org(con, store.Org(
                id=store.foreign_org_id(country=claim.object_country, name=claim.object_name),
                name=claim.object_name, name_en=None if re.search("[а-яё]", claim.object_name, re.I) else claim.object_name,
                kind="foreign", country=claim.object_country))
    if target is None or target == org["id"]:
        return False
    if claim.relation == "owner_ended":
        con.execute("INSERT OR REPLACE INTO page_withdrawal(subject, object, source_id, valid_from) VALUES (?, ?, ?, ?)",
                    (subject, store.ref("org", target), source_id, effective_date(claim)))
        return True
    companies.setdefault(target, []).append(claim)
    return False


def aggregate_ends(claims):
    other = [c for c in claims if c.relation != "owner" or c.object_type not in _MARKERS]
    for kind in _MARKERS:
        group = [c for c in dict.fromkeys(claims) if c.relation == "owner" and c.object_type == kind]
        if group:
            shares = [c.share for c in group]
            total = round(sum(shares), 4) if None not in shares else None
            other.append(replace(group[0], share=total if total is not None and total <= 100 else None))
    return other


def page_content(con, page, text):
    content = text.encode("utf-8")
    # При смене типа документа оставляем старый источник для уже принятых сборок.
    digest = hashlib.sha256(content).hexdigest()
    former = con.execute("SELECT kind FROM source WHERE url = ? AND content_sha256 = ?", (page.url, digest)).fetchone()
    if former and former["kind"] != page.kind:
        content = page.kind.encode("ascii") + b"\0" + content
    return content


def save(con: sqlite3.Connection, org: sqlite3.Row, page: OwnerPage, text: str, accepted: list[ExtractedClaim],
         resolve_ru) -> int:
    content = page_content(con, page, text)
    targets = {}
    if resolve_ru:
        for claim in accepted:
            if claim.object_type == "company" and claim.relation in ("owner", "owner_ended") and _is_ru(claim):
                name = searchable_name(claim.object_name, claim.quote)
                if name not in targets:
                    try:
                        targets[name] = resolve_ru(name)
                    except store.StoreError:
                        targets[name] = None
    with tx(con), store.reread(con, page.url, content) as stated:
        source_id = store.add_source(con, url=page.url, kind=page.kind, publisher=registrable_domain(page.url),
                                     content=content)
        companies = {}
        written = sum(int(_write(con, org, claim, source_id,
                                 targets.get(searchable_name(claim.object_name, claim.quote)), stated, companies))
                      for claim in aggregate_ends(accepted))
        subject = store.ref("org", org["id"])
        for target, mentions in companies.items():
            share = store.document_share(c.share for c in mentions)
            best = next((c for c in mentions if c.share == share), mentions[0])
            obj = store.ref("org", target)
            stated[(subject, "owner", obj)] = share
            written += int(bool(store.add_claim(con, subject=subject, relation="owner", obj=obj, source_id=source_id,
                                                method="llm", quote=quote_ref(best.quote), share_exact=share,
                                                valid_from=effective_date(best))))
        return written


def note_page(con: sqlite3.Connection, org_id: str, url: str, outcome: str, detail: str = "",
              truncated: bool = False, *, digest: str | None = None, empty: bool = False) -> None:
    now = clock.now_iso()
    with tx(con):
        if digest:
            con.execute("INSERT OR REPLACE INTO owner_page_version(org_id, url, sha, checked_at, empty) "
                        "VALUES (?, ?, ?, ?, ?)", (org_id, url, digest, now, empty))
        con.execute("INSERT INTO owner_page_check(org_id, url, checked_at, outcome, detail, truncated) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(org_id, url) DO UPDATE SET checked_at = excluded.checked_at, "
                    "outcome = excluded.outcome, detail = excluded.detail, truncated = excluded.truncated",
                    (org_id, url, now, outcome, detail, int(truncated)))


def _has_claims(con: sqlite3.Connection, org: sqlite3.Row, url: str, sha: str) -> bool:
    row = con.execute("SELECT 1 FROM claim c JOIN source s ON s.id = c.source_id WHERE c.subject = ? AND s.url = ? "
                      "AND s.content_sha256 = ?", (store.ref("org", org["id"]), url, sha)).fetchone()
    return row is not None


def _read_page(con, org, page: OwnerPage, http, llm, names, counts, resolve_ru) -> bool:
    """Одна страница юрлица: True — страница прочитана (утверждения записаны или отвергнуты). Итог — note_page."""
    def done(read: bool, outcome: str, detail: str = "", truncated: bool = False) -> bool:
        note_page(con, org["id"], page.url, outcome, detail, truncated)
        return read

    try:
        text = page_text(http, page.url, page.pdf_pages, page.text_from)
    except RobotsDenied as exc:
        counts["blocked"] += 1
        return done(False, "blocked", str(exc))
    except PageError as exc:
        counts["errors"] += 1
        return done(False, "text_from" if isinstance(exc, TextFromMissing) else "error", str(exc))
    counts["pages"] += 1
    # заглушка с кодом 200 (проверка браузера, стена cookie, SPA) или чужая страница; на своём сайте юрлицо
    # называет сам адрес
    if not page.own_site and not mentions_any(text, names):
        counts["unmentioned"] += 1
        return done(False, "unmentioned")
    truncated = len(text) > MAX_TEXT  # LLM видит только начало: нужный абзац мог не попасть
    counts["truncated"] += int(truncated)
    try:
        accepted, rejected = extract(llm, org, page, text, names)
    except LlmBadOutput as exc:  # в тексте ошибки LLM бывает ответ модели — в итог идёт только тип
        return done(True, "llm_error", type(exc).__name__, truncated)
    except LlmError as exc:  # шлюз недоступен — не повод откладывать юрлицо на 30 дней
        counts["errors"] += 1
        return done(False, "llm_error", type(exc).__name__, truncated)
    counts["rejected"] += rejected
    digest = hashlib.sha256(page_content(con, page, text)).hexdigest()
    written = 0
    if accepted:
        try:
            written = save(con, org, page, text, accepted, resolve_ru)
        except EgrulLimit:
            raise  # капча или лимит: шаг останавливается, юрлицо остаётся в очереди
        except EgrulError as exc:  # ЕГРЮЛ недоступен — страница не прочитана, юрлицо перепроверится в следующий запуск
            counts["errors"] += 1
            return done(False, "error", f"ЕГРЮЛ: {type(exc).__name__}", truncated)
        counts["claims"] += written
    outcome = "claims" if written or accepted and _has_claims(con, org, page.url, digest) else "no_claims"
    detail = f"принято {len(accepted)}, записано {written}, отвергнуто {rejected}"
    note_page(con, org["id"], page.url, outcome, detail, truncated, digest=digest, empty=not accepted and not rejected)
    return True


def _read_safely(con, org, page: OwnerPage, http, llm, names, counts, resolve_ru) -> bool:
    """_read_page, но сбой данных или кода на одной странице (StoreError, ошибка sqlite) — ошибка её чтения, а не
    падение шага: остальные страницы и юрлица очереди читаются, как в recheck.check_edge. Капча ЕГРЮЛ идёт выше."""
    try:
        return _read_page(con, org, page, http, llm, names, counts, resolve_ru)
    except EgrulLimit:
        raise
    except Exception as exc:  # в тексте ошибки могут быть слова страницы — в итог идёт только тип
        counts["errors"] += 1
        note_page(con, org["id"], page.url, "error", type(exc).__name__)
        return False


def run(con: sqlite3.Connection, http, llm, settings, pages: list[OwnerPage], *, resolve_ru=None) -> dict[str, int]:
    counts = {"orgs": 0, "pages": 0, "claims": 0, "rejected": 0, "blocked": 0, "errors": 0, "unmentioned": 0,
              "truncated": 0, "no_pages": 0, "not_gap": 0, "stopped": 0}
    listed = by_org(pages)
    orgs = gap_orgs(con)
    counts["no_pages"] = sum(1 for org in orgs if org["id"] not in listed)
    # страницы юрлиц без открытого конца (или с владельцем из реестра) не читаются: запись в файле устарела
    # или в ней опечатка в id
    gap_ids = {org["id"] for org in orgs}
    counts["not_gap"] = sum(len(org_pages) for org_id, org_pages in listed.items() if org_id not in gap_ids)
    cutoff = clock.days_ago_iso(RECHECK_DAYS)
    checked = {(row["org_id"], row["url"]): row for row in con.execute("SELECT * FROM owner_page_check")}
    due = []
    for org in orgs:
        pending = []
        for page in listed.get(org["id"], ()):
            previous = checked.get((org["id"], page.url))
            signature = hashlib.sha256(repr(page).encode("utf-8")).hexdigest()
            key = f"gaps-config:{org['id']}:{page.url}"
            if (not previous or previous["checked_at"] < cutoff or org["gaps_checked_at"] is None
                    or previous["outcome"] in ("error", "llm_error") or store.meta_get(con, key) != signature):
                pending.append(page)
        if pending:
            due.append((org, pending))
    for org, pending in due[:settings.gaps_max_orgs]:
        names = [n for n in (org["name"], org["name_en"]) if n]
        try:
            read = []
            for page in pending:
                read.append(_read_safely(con, org, page, http, llm, names, counts, resolve_ru))
                store.meta_set(con, f"gaps-config:{org['id']}:{page.url}", hashlib.sha256(repr(page).encode("utf-8")).hexdigest())
        except EgrulLimit:
            counts["stopped"] = 1  # юрлицо не отмечается проверенным — следующий запуск начнёт с него
            break
        counts["orgs"] += 1
        if any(read):  # все страницы с ошибкой — юрлицо перепроверится в следующий запуск
            with tx(con):
                con.execute("UPDATE org SET gaps_checked_at = ? WHERE id = ?", (clock.now_iso(), org["id"]))
    return counts
