"""Ручное пополнение config/owner-pages.toml: очередь открытых концов цепочек по охвату полки (owner-pages-queue) и
сухая проба новой записи (owner-page-try). Адреса подбирает человек — поисковиков и автоматического подбора нет
(решение владельца 2026-10-09). Обе команды базу не меняют, имён физлиц и цитат не печатают."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from brands import clock, export, owner_pages, resolve
from brands.display import org_display
from brands.evidence import mentions_any
from brands.http import RobotsDenied
from brands.llm import MAX_TEXT, ExtractedClaim, LlmError
from brands.norm import is_generic
from brands.owner_pages import OwnerPage, OwnerPagesError
from brands.site.text import END_LABELS
from brands.site.pages import STEP_RELATION
from brands.steps import gaps, reports

READ_ERRORS = ("blocked", "error", "unmentioned", "llm_error", "no_claims")
OBJECT_TYPES = {"company": "компания", "person": "физлица", "state": "государство", "fund": "фонд"}


@dataclass
class QueueRow:
    org_id: str
    name: str
    ends: list[str]                 # коды открытых концов (GAP_ENDS) без «end:»
    brands: list[str]               # названия брендов, чья опубликованная цепочка проходит через юрлицо
    items: int                      # свежих товаров этих брендов на полке (окно resolve.shelf_cutoff)
    rank_impact: int
    checked_at: str | None          # org.gaps_checked_at
    pages: list[tuple[OwnerPage, sqlite3.Row | None]]  # записи owner-pages и итог их последнего чтения


def _brands_through(con: sqlite3.Connection, settings, pages: list[OwnerPage]) -> dict[str, set[str]]:
    """Юрлицо → бренды последней принятой сборки, чья цепочка до вершины проходит через него (как в export.collect:
    walk_up с контролем по отчёту группы). Бренды-псевдонимы из generic_brand_names не публикуются — не считаются."""
    build_id = resolve.latest_ok_build(con)
    if build_id is None:
        return {}
    edges = resolve.load_build_edges(con, build_id)
    by_subject = resolve.index(edges)
    stats = json.loads(con.execute("SELECT stats FROM build WHERE id = ?", (build_id,)).fetchone()[0])
    controlled = (frozenset(map(tuple, stats["consolidated"])) if "consolidated" in stats
                  else resolve.consolidated(con, edges, pages))
    names = dict(con.execute("SELECT id, name FROM brand").fetchall())
    out: dict[str, set[str]] = defaultdict(set)
    for ref in resolve.load_build_tops(con, build_id):
        brand_id = ref.removeprefix("brand:")
        if is_generic(names.get(brand_id, ""), settings.generic_brand_names):
            continue
        for start in resolve.brand_starts(by_subject, ref)[1]:
            for org_ref in resolve.ownership_path(by_subject, start, controlled, stats.get("combined_control", {}))[0]:
                out[org_ref].add(brand_id)
    return out


def _rank_impact(con, settings, through):
    build = resolve.latest_ok_build(con)
    if not build:
        return {}
    tops = resolve.load_build_tops(con, build)
    groups = defaultdict(lambda: defaultdict(float))
    affected = defaultdict(lambda: defaultdict(int))
    routes = defaultdict(set)
    for org, brands in through.items():
        for brand in brands:
            routes[brand].add(org)
    for category, brand, items in con.execute(
            "SELECT category_id, brand_id, count(*) FROM shelf_item WHERE observed_at >= ? GROUP BY 1,2",
            (resolve.shelf_cutoff(con),)):
        if category not in settings.categories:
            continue
        owners = tops.get(f"brand:{brand}", ("none", []))[1]
        for group in owners:
            groups[category][group] += items / len(owners)
        for ref in routes[brand]:
            affected[ref][category] += items
    impact = defaultdict(int)
    for category, totals in groups.items():
        ranked = sorted(totals.values(), reverse=True)
        if len(ranked) >= 2:
            for ref, counts in affected.items():
                if category in counts and counts[category] >= ranked[0] - ranked[1]:
                    impact[ref] += 1
    return impact


def queue(con: sqlite3.Connection, settings) -> list[QueueRow]:
    """Юрлица с открытым концом (gaps.gap_orgs): свежие товары ↓, бренды ↓, id."""
    pages = owner_pages.load(settings.owner_pages_path)
    listed = owner_pages.by_org(pages)
    through = _brands_through(con, settings, pages)
    impact = _rank_impact(con, settings, through)
    names = dict(con.execute("SELECT id, name FROM brand").fetchall())
    fresh = dict(con.execute("SELECT brand_id, COUNT(*) FROM shelf_item WHERE observed_at >= ? GROUP BY 1",
                             (resolve.shelf_cutoff(con),)).fetchall())
    ends: dict[str, set[str]] = defaultdict(set)
    for c in resolve.live_claims(con):
        if c["relation"] == "chain_end" and c["object"] in gaps.GAP_ENDS:
            ends[c["subject"]].add(c["object"].removeprefix("end:"))
    checks = {(r["org_id"], r["url"]): r for r in con.execute("SELECT * FROM owner_page_check")}
    rows = []
    for org in gaps.gap_orgs(con):
        brand_ids = through.get(f"org:{org['id']}", set())
        rows.append(QueueRow(
            org_id=org["id"], name=org_display(org["name"], org["id"], settings.display_names),
            ends=sorted(ends[f"org:{org['id']}"]), brands=sorted(names.get(b, b) for b in brand_ids),
            rank_impact=impact.get(f"org:{org['id']}", 0),
            items=sum(fresh.get(b, 0) for b in brand_ids), checked_at=org["gaps_checked_at"],
            pages=[(p, checks.get((p.org, p.url))) for p in listed.get(org["id"], [])]))
    return sorted(rows, key=lambda r: (-r.rank_impact, -r.items, -len(r.brands), r.org_id))


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def _outcome(check: sqlite3.Row | None) -> str:
    if check is None:
        return "не читалась"
    return (f"{gaps.OUTCOMES.get(check['outcome'], check['outcome'])} ({check['checked_at'][:10]})"
            + (", текст урезан для LLM" if check["truncated"] else ""))


def _brands_cell(brands: list[str]) -> str:
    if not brands:
        return "0"
    return f"{len(brands)}: " + ", ".join(brands[:3]) + (" …" if len(brands) > 3 else "")


def _page_list(rows: list[QueueRow], outcomes: tuple[str, ...]) -> list[str]:
    out = []
    for r in rows:
        for p, check in r.pages:
            if check is not None and check["outcome"] in outcomes:
                detail = (check["detail"] or "").removeprefix(f"{p.url}: ")  # у PageError адрес — в начале
                out.append(f"- {r.name} `{r.org_id}` — {p.url}: {_outcome(check)}" + (f"; {detail}" if detail else ""))
    return out or ["- нет"]


def render(con: sqlite3.Connection, settings, rows: list[QueueRow], *, limit: int | None = None) -> str:
    """Отчёт в Markdown: таблица очереди (limit — первые строки), затем страницы с ошибкой чтения и без строки
    text_from — у всех юрлиц очереди."""
    with_pages = sum(1 for r in rows if r.pages)
    lines = [f"# Очередь страниц о владельцах — {clock.today().isoformat()}", "",
             f"Сборка {resolve.latest_ok_build(con) or '—'}. Открытых концов: {len(rows)}, с записями owner-pages: "
             f"{with_pages}, без записей: {len(rows) - with_pages}. Товары — свежие, окно полки "
             f"{resolve.SHELF_FRESH_DAYS} дней.", "",
             "Влияние — число ниш, где товаров не меньше разрыва между лидером и вторым местом.", "",
             "| # | Юрлицо | Конец | Товаров | Влияние | Бренды | Проверено gaps | Записи owner-pages |",
             "|---|---|---|---|---|---|---|---|"]
    for n, r in enumerate(rows[:limit] if limit else rows, 1):
        pages = "; ".join(f"{p.url} — {_outcome(check)}" for p, check in r.pages) or "нет"
        lines.append(f"| {n} | {_cell(r.name)} `{r.org_id}` | {_cell('; '.join(END_LABELS.get(e, e) for e in r.ends))}"
                     f" | {r.items} | {r.rank_impact} | {_cell(_brands_cell(r.brands))} | {(r.checked_at or '—')[:10]} "
                     f"| {_cell(pages)} |")
    today = clock.today()
    latest = today.year - (1 if today.month >= 4 else 2)
    stale = [p for p in owner_pages.load(settings.owner_pages_path) if p.report_year and p.report_year < latest]
    lines += ["", "## Обновить годовые отчёты", ""]
    lines += [f"- {p.org} · {p.report_year} · {p.url}" for p in stale] or ["- нет"]
    lines += ["", "## Ошибки чтения", "", *_page_list(rows, READ_ERRORS),
              "", "## Обновить text_from", "", *_page_list(rows, ("text_from",))]
    return "\n".join(lines) + "\n"


def review_priorities(con: sqlite3.Connection, settings, *, limit: int | None = None) -> str:
    build = resolve.latest_ok_build(con)
    if build is None:
        return "Нет принятой сборки.\n"
    data = export.collect(con, settings, build)
    edges = resolve.load_build_edges(con, build)
    index = resolve.index(edges)
    reviewed = json.loads(con.execute("SELECT stats FROM build WHERE id = ?", (build,)).fetchone()[0])
    controlled = frozenset(map(tuple, reviewed.get("consolidated", ())))
    pending = {r[0] for r in con.execute("SELECT edge_key FROM recheck WHERE done_at IS NULL")}
    conflicts = {ref for ref in index if resolve.control_conflict(index, ref, controlled)}
    queue = {e.key: e for e in edges if e.key in pending or (e.subject in conflicts and e.relation == "owner")}
    brands = {b["id"]: b for b in data["brands"]}
    sources = {s["id"]: s for s in data["sources"]}
    affected: dict[str, set[str]] = defaultdict(set)
    by_org: dict[str, set[str]] = defaultdict(set)
    for brand in brands.values():
        for chain in brand["chains"]:
            subject = f"brand:{brand['id']}"
            for step in chain["steps"]:
                obj = step["ref"]
                affected[f"{subject}|{STEP_RELATION[step['kind']]}|{obj}"].add(brand["id"])
                if obj.startswith("org:"):
                    by_org[obj].add(brand["id"])
                if step["kind"] != "end":
                    subject = obj
        for mark in brand["trademarks"]:
            if mark["level"] == "unconfirmed":
                affected[f"brand:{brand['id']}|uses_trademark|{mark['ref']}"].add(brand["id"])
    displayed = {key: set(ids) for key, ids in affected.items()}
    slugs = {org["id"]: org["slug"] for org in data["orgs"]}
    for edge in edges:
        if edge.relation in ("owner", "chain_end") and edge.subject in by_org:
            affected[edge.key].update(by_org[edge.subject])
    counts = {}
    for key in pending | queue.keys():
        ref = key.split("|", 1)[0]
        ids = affected[key] | (by_org[ref] if ref in conflicts else set())
        counts[key] = (sum(sum(brands[b]["shelf"].values()) for b in ids), ids)
    lines = [f"# Очередь проверки — сборка {build}", ""]
    for key in sorted(counts, key=lambda k: (-counts[k][0], -len(counts[k][1]), k))[:limit]:
        items, ids = counts[key]
        e = queue.get(key)
        used = [sources[i] for i in e.source_ids if i in sources] if e else []
        latest = e.checked_at[:10] if e else "—"
        niches = sorted({c for b in ids for c in brands[b]["shelf"] if c in settings.categories})
        routes = [f"[{_cell(brands[b]['name'])}](/brand/{b}/#edge-{resolve.edge_id(key)})"
                  if b in displayed.get(key, ()) else f"[{_cell(brands[b]['name'])}](/brand/{b}/)" for b in sorted(ids)]
        if e and e.subject in slugs and not displayed.get(key):
            routes.append(f"[Звено компании](/company/{slugs[e.subject]}/#edge-{resolve.edge_id(key)})")
        lines += [f"- {reports.describe(con, key)}. Свежих товаров: {items}. Проверка: {latest}.",
                  "  Марки: " + (", ".join(routes) or "—"),
                  "  Ниши: " + (", ".join(settings.categories[c].name for c in niches) or "—"),
                  "  Источники: " + (", ".join(f"[{s['kind']}]({s['url']})" for s in used) or "—")]
    return "\n".join(lines) + "\n"


def review_build(con: sqlite3.Connection, settings, build_id: int, limit: int | None = None) -> str:
    row = con.execute("SELECT id FROM build WHERE id = ? AND status = 'held'", (build_id,)).fetchone()
    if row is None:
        raise ValueError(f"нет остановленной сборки {build_id}")
    base = con.execute("SELECT MAX(id) FROM build WHERE id < ? AND status = 'ok'", (build_id,)).fetchone()[0]
    if base is None:
        raise ValueError("нет принятой сборки для сравнения")
    before, after = (resolve.load_build_tops(con, i) for i in (base, build_id))
    shelf = dict(con.execute("SELECT 'brand:' || brand_id, COUNT(*) FROM shelf_item WHERE observed_at >= ? GROUP BY brand_id",
                             (resolve.shelf_cutoff(con),)))
    changes = {r[0] for r in con.execute("SELECT substr(entity, 6) FROM change_log WHERE build_id = ? AND entity LIKE 'edge:%'",
                                        (build_id,))}
    affected = defaultdict(set)
    versions = []
    for version, tops in ((base, before), (build_id, after)):
        edges = resolve.load_build_edges(con, version)
        versions.append({e.key: e for e in edges})
        index = resolve.index(edges)
        stats = json.loads(con.execute("SELECT stats FROM build WHERE id = ?", (version,)).fetchone()[0])
        controlled = frozenset(map(tuple, stats.get("consolidated", ())))
        for ref in tops:
            relevant = {ref}
            relevant.update(e.object for e in index.get(ref, ()) if e.relation == "uses_trademark")
            for start in resolve.brand_starts(index, ref)[1]:
                relevant.update(resolve.walk_up(index, start, controlled))
            for subject in relevant:
                affected[ref].update(e.key for e in index.get(subject, ()) if e.key in changes)

    def describe_edge(key):
        old, new = (v.get(key) for v in versions)
        action = "снято" if not new else "добавлено" if not old else "изменено"
        values = [f"{e.level}" + (f" {e.share_exact:g}%" if e.share_exact is not None else "") if e else "—"
                  for e in (old, new)]
        ids = sorted({i for e in (old, new) if e for i in e.source_ids})
        urls = con.execute(f"SELECT url FROM source WHERE id IN ({', '.join('?' * len(ids))}) ORDER BY id", ids)
        sources = ", ".join(f"[источник]({r[0]})" for r in urls) or "—"
        return f"{action}: {reports.describe(con, key)}. {' → '.join(values)}. Источники: {sources}."

    changed = [b for b in before.keys() | after.keys() if before.get(b) != after.get(b) or affected[b]]
    lines = [f"# Сборка {build_id} относительно принятой сборки {base}", "", f"Изменено связей: {len(changes)}."]
    for ref in sorted(changed, key=lambda b: (-shelf.get(b, 0), b))[:limit]:
        old, new = (entry.get(ref, ("none", []))[1] for entry in (before, after))
        lines += [f"- {ref[6:]} — свежих товаров: {shelf.get(ref, 0)}.",
                  f"  Группа: {', '.join(old) or '—'} → {', '.join(new) or '—'}."]
        lines.extend("  " + describe_edge(key) for key in sorted(affected[ref]))
    detached = changes.difference(*affected.values())
    lines.extend("- " + describe_edge(key) for key in sorted(detached)[:limit])
    return "\n".join(lines) + "\n"


def describe(claim: ExtractedClaim) -> str:
    """Принятое утверждение без цитаты; название — только у компании."""
    if claim.relation == "listed":
        return "акции обращаются на бирже"
    what = OBJECT_TYPES.get(claim.object_type, claim.object_type)
    if claim.object_type == "company":
        what += f" {claim.object_name}" + (f" ({claim.object_country})" if claim.object_country else "")
    if claim.relation == "owner_ended":
        return "владение прекращено — " + what + (f" с {claim.date}" if claim.date else "")
    return f"владелец — {what}" + (f", доля {claim.share:g}%" if claim.share is not None else "")


def toml_lines(page: OwnerPage) -> list[str]:
    """Запись для config/owner-pages.toml; строки JSON — допустимые базовые строки TOML."""
    def q(s: str) -> str:
        return json.dumps(s, ensure_ascii=False)

    lines = ["[[page]]", f"org = {q(page.org)}", f"url = {q(page.url)}", f"kind = {q(page.kind)}"]
    if page.pdf_pages:
        lines.append(f"pdf_pages = {q(page.pdf_pages)}")
    if page.report_year:
        lines.append(f"report_year = {page.report_year}")
    if page.text_from:
        lines.append(f"text_from = {q(page.text_from)}")
    if page.own_site:
        lines.append("own_site = true")
    if page.subsidiary_of:
        lines.append(f"subsidiary_of = {{ name = {q(page.subsidiary_of[0])}, country = {q(page.subsidiary_of[1])} }}")
    if page.note:
        lines.append(f"note = {q(page.note)}")
    return lines


def try_page(con: sqlite3.Connection, http, llm, record: dict) -> tuple[int, list[str]]:
    """Сухая проба записи owner-pages: формат (owner_pages.parse), юрлицо в базе, robots.txt и текст (gaps.page_text),
    название юрлица на странице, LLM и правила приёма (gaps.extract). Ничего не пишет — ни source, ни claim, ни кеш.
    Код 1 — запись в таком виде шагу gaps не годится."""
    try:
        (page,) = owner_pages.parse({"page": [record]})
    except OwnerPagesError as exc:
        return 1, [f"запись: {exc}"]
    org = con.execute("SELECT * FROM org WHERE id = ?", (page.org,)).fetchone()
    if org is None:
        return 1, [f"{page.org}: юрлица нет в базе"]
    lines = [f"юрлицо: {org['name']} `{org['id']}`"]
    try:
        text = gaps.page_text(http, page.url, page.pdf_pages, page.text_from)
    except RobotsDenied as exc:
        return 1, lines + [f"robots.txt: {exc}"]
    except gaps.TextFromMissing as exc:
        return 1, lines + [f"обновить text_from: {exc}"]
    except gaps.PageError as exc:
        return 1, lines + [f"ошибка чтения: {exc}"]
    lines.append(f"текст: {len(text)} символов, " + (f"урезан — LLM видит первые {MAX_TEXT}" if len(text) > MAX_TEXT
                                                     else "LLM видит целиком"))
    names = [n for n in (org["name"], org["name_en"]) if n]
    if not page.own_site and not mentions_any(text, names):
        return 1, lines + ["на странице нет названия юрлица: заглушка, проверка браузера или чужая страница"]
    try:
        accepted, rejected = gaps.extract(llm, org, page, text, names)
    except LlmError as exc:  # в тексте ошибки бывает ответ модели — печатается только тип
        return 1, lines + [f"LLM: {type(exc).__name__}"]
    lines.append(f"утверждений: принято {len(accepted)}, отвергнуто {rejected}")
    lines += [f"  - {describe(c)}" for c in accepted]
    return 0, lines + ["", "запись для config/owner-pages.toml:", *toml_lines(page)]
