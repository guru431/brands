"""Шаг 7. Сборка: утверждения → опубликованные связи, верхние владельцы, журнал изменений, предохранитель."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, replace

from brands import clock, owner_pages, store
from brands.db import tx
from brands.makers import label_orgs
from brands.norm import match_key, org_query
from brands.sources import rospatent

LEVEL_RANK = {"registry": 3, "company_report": 2, "press": 1, "unconfirmed": 0}
KIND_LEVEL = {"registry": "registry", "company_report": "company_report", "retailer": "company_report",
              "press": "press"}
OWNERSHIP = ("owner", "chain_end")
SNAPSHOT = (*OWNERSHIP, "holder")  # отношения, у которых реестр присылает снимок целиком
FILLABLE = {"end:ao_not_disclosed", "end:foreign_untraced", "end:not_researched"}
# Пояснения ГИР БО: годовой документ — снимок, как выписка реестра; старше позапрошлого года не действуют (2Б, 6.1).
SNAPSHOT_PUBLISHERS = frozenset({"bo.nalog.gov.ru"})
MAX_DEPTH = 20
# В долю полки идут товары, которые видели не раньше чем за столько дней до самого свежего наблюдения: строки
# shelf_item не удаляются, а обход полки — раз в месяц (между обходами до 35 дней). Товар выпадает, когда его нет
# два обхода подряд; один сорванный обход долей не меняет. Решение владельца 2026-10-12. То же окно — у текущих
# производителей по этикеткам (shelf_makers); выгрузка берёт его как export.SHELF_FRESH_DAYS.
SHELF_FRESH_DAYS = 45


@dataclass(frozen=True)
class Edge:
    subject: str
    relation: str
    object: str
    share_exact: float | None
    share_min: float | None
    share_max: float | None
    valid_from: str | None
    level: str
    source_ids: tuple[int, ...]
    checked_at: str

    @property
    def key(self) -> str:
        return f"{self.subject}|{self.relation}|{self.object}"

    @property
    def confirmed_holder(self) -> bool:
        return self.relation == "holder" and self.level != "unconfirmed"


def edge_id(key: str) -> str:
    """Короткий id звена «субъект|отношение|объект» для форм сайта и жалоб (одинаков на сайте и в конвейере)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


@dataclass
class BuildResult:
    build_id: int
    status: str
    stats: dict
    changes: list[dict]


def load_claims(con: sqlite3.Connection, *, subject: str | None = None) -> list[dict]:
    """Утверждения с источником и итогом последней перепроверки (check_result). Перепроверка старше последнего
    получения источника не считается: источник собран заново позже — его слово свежее (check_result = None).
    subject — только утверждения о нём (для current_claims этого достаточно: снимок реестра — по субъекту)."""
    where, params = ("AND c.subject = ?", (subject,)) if subject else ("", ())
    rows = con.execute(
        "SELECT c.*, s.kind AS source_kind, s.publisher, s.url, s.retrieved_at, s.published_at, "
        "o.id AS source_observation, "
        "(SELECT k.result FROM claim_check k WHERE k.claim_id = c.id AND k.checked_at >= s.retrieved_at "
        "ORDER BY k.id DESC LIMIT 1) AS check_result "
        "FROM claim c JOIN source s ON s.id = c.source_id LEFT JOIN source_observation o ON o.source_id = s.id "
        "WHERE NOT (c.relation IN ('owner', 'chain_end') AND s.kind IN ('company_report', 'press') AND EXISTS ("
        "SELECT 1 FROM owner_page_version v JOIN owner_page_check p ON p.org_id = v.org_id AND p.url = v.url "
        "WHERE 'org:' || v.org_id = c.subject AND v.url = s.url AND v.sha != s.content_sha256 "
        "AND v.checked_at >= s.retrieved_at AND v.checked_at = p.checked_at AND p.outcome = 'no_claims' "
        "AND v.empty = 1 AND p.truncated = 0)) "
        "AND NOT (c.relation = 'owner' AND s.kind IN ('company_report', 'press') AND EXISTS ("
        "SELECT 1 FROM page_withdrawal w JOIN source ws ON ws.id = w.source_id "
        "LEFT JOIN source_observation wo ON wo.source_id = ws.id "
        "WHERE w.subject = c.subject AND w.object = c.object AND ws.url = s.url "
        "AND (w.valid_from IS NULL OR w.valid_from <= ?) AND "
        "(ws.retrieved_at > s.retrieved_at OR (ws.retrieved_at = s.retrieved_at AND "
        "COALESCE(wo.id, 0) >= COALESCE(o.id, 0))))) " + where,
        (clock.today().isoformat(), *params))
    return [dict(r) for r in rows]


def current_claims(claims: list[dict]) -> list[dict]:
    """По реестрам и пояснениям ГИР БО — только последний снимок пары (субъект, издатель); о владельцах с прочих
    страниц — последняя полученная версия пары (субъект, адрес страницы): разные страницы не смешиваются. Прежние
    снимки и версии остаются историей. Пояснения за период раньше позапрошлого года не публикуются: АО возвращается
    к концу из реестра. valid_to — последний день действия отношения: позже него утверждение не действует."""
    def snapshot(c):
        if c["source_kind"] == "registry" or c["publisher"] in SNAPSHOT_PUBLISHERS:
            return (c["subject"], c["publisher"]) if c["relation"] in SNAPSHOT else None
        return (c["subject"], c["url"]) if c["relation"] in OWNERSHIP else None

    expired = f"{clock.today().year - 2}-12-31"
    claims = [c for c in claims
              if not (c["publisher"] in SNAPSHOT_PUBLISHERS and (c.get("published_at") or "") < expired)]
    today = clock.today().isoformat()
    latest = {}
    for c in claims:
        if c.get("valid_from") and c["valid_from"] > today:
            continue
        if key := snapshot(c):
            latest[key] = max(latest.get(key, ("", False, 0)), _source_version(c))
    return [c for c in claims if not (c.get("valid_from") and c["valid_from"] > today)
            and (not (key := snapshot(c)) or _source_version(c) == latest[key])
            and not (c.get("valid_to") and c["valid_to"] < today)]


def _source_version(claim: dict) -> tuple[str, bool, int]:
    order = claim.get("source_observation")
    return claim["retrieved_at"], order is not None, order if order is not None else claim.get("source_id", 0)


def _live(claims: list[dict]) -> list[dict]:
    # перепроверка по жалобе: источник больше этого не подтверждает
    return [c for c in current_claims(claims) if c.get("check_result") != "refuted"]


def live_claims(con: sqlite3.Connection) -> list[dict]:
    """Действующие утверждения: current_claims без опровергнутых перепроверкой — то, на чём стоит сборка. По ним же
    шаги gaps и girbo выбирают цели: старый снимок реестра юрлицо из очереди не убирает."""
    return _live(load_claims(con))


def _level(evidence: list[dict]) -> str:
    levels = {KIND_LEVEL[e["source_kind"]] for e in evidence}
    for level in ("registry", "company_report"):
        if level in levels:
            return level
    return "press" if len({e["publisher"] for e in evidence}) >= 2 else "unconfirmed"


def _top_rank(edges: list[Edge]) -> list[Edge]:
    if not edges:
        return []
    top = max(LEVEL_RANK[e.level] for e in edges)
    return [e for e in edges if LEVEL_RANK[e.level] == top]


def _apply_precedence(edges: list[Edge]) -> list[Edge]:
    out: list[Edge] = []
    ownership: dict[str, list[Edge]] = defaultdict(list)
    for e in edges:
        (ownership[e.subject] if e.relation in OWNERSHIP else out).append(e)
    for own in ownership.values():
        registry = [e for e in own if e.level == "registry"]
        others = [e for e in own if e.level != "registry"]
        if not registry:
            out += _top_rank(others)
        elif all(e.relation == "chain_end" and e.object in FILLABLE for e in registry):
            fill = _top_rank(others)
            filled = any(e.level != "unconfirmed" for e in fill)
            out += fill + ([] if filled else registry)
        else:
            out += registry
    return out


def index(edges: list[Edge]) -> dict[str, list[Edge]]:
    by_subject: dict[str, list[Edge]] = defaultdict(list)
    for e in edges:
        by_subject[e.subject].append(e)
    return by_subject


def _confirm_trademark_links(edges: list[Edge], retailer_refs: frozenset[str], enabled: bool,
                             controlled: Collection[tuple[str, str]]) -> list[Edge]:
    by_subject = index(edges)
    out = []
    for e in edges:
        if e.relation == "uses_trademark":
            if not enabled:
                e = replace(e, level="unconfirmed")
            elif e.level == "unconfirmed":
                holders = {h.object for h in by_subject.get(e.object, []) if h.confirmed_holder}
                makers = {m.object for m in by_subject.get(e.subject, [])
                          if m.relation == "manufacturer" and m.level != "unconfirmed"}
                maker_group: set[str] = set()
                for maker in makers:
                    maker_group.update(walk_up(by_subject, maker, controlled))
                if any(set(walk_up(by_subject, h, controlled)) & (maker_group | retailer_refs) for h in holders):
                    e = replace(e, level="press")
        out.append(e)
    return out


def shelf_cutoff(con: sqlite3.Connection) -> str:
    """Начало окна свежей полки: SHELF_FRESH_DAYS до самого свежего наблюдения shelf_item; полки нет — пустая строка."""
    latest = con.execute("SELECT MAX(observed_at) FROM shelf_item").fetchone()[0]
    return (dt.datetime.fromisoformat(latest) - dt.timedelta(days=SHELF_FRESH_DAYS)).isoformat() if latest else ""


def shelf_makers(con: sqlite3.Connection, label_errors: Collection[tuple[str, str]] = (),
                 retailer_inns: Collection[str] = ()) -> dict[str, frozenset[str]]:
    """Текущие производители брендов по этикеткам: бренд → юрлица, которые называют его свежие строки shelf_item
    (окно shelf_cutoff, как у долей полки; юрлицо пары «бренд + этикетка» — makers.label_orgs). У бренда без свежих
    строк — по всем его строкам: история остаётся, а в доли он и так не идёт. Бренд на полке без юрлица пары — пустое
    множество. Строка из label_errors (ошибка карточки) производителя не называет: звено, опубликованное до записи
    пары в конфиг, становится устаревшим."""
    makers: dict[str, set[str]] = defaultdict(set)
    banned = store.label_error_brands(con, label_errors)
    orgs = label_orgs(con, retailer_inns)
    rows = con.execute("SELECT brand_id, manufacturer_norm, observed_at >= ? FROM shelf_item",
                       (shelf_cutoff(con),)).fetchall()
    on_shelf = {r[0] for r in rows if r[2]}
    for brand_id, maker_norm, fresh in rows:
        if brand_id in on_shelf and not fresh:
            continue  # товар пропал с полки, а свежие товары бренда есть
        org_id = orgs.get((brand_id, maker_norm))
        named = org_id and (maker_norm, brand_id) not in banned
        makers[f"brand:{brand_id}"] |= {f"org:{org_id}"} if named else set()
    return {brand: frozenset(orgs) for brand, orgs in makers.items()}


def _stale_label(c: dict, makers: dict[str, frozenset[str]]) -> bool:
    """Звено «бренд → производитель» — с карточки или из реестра деклараций, — которого текущие строки полки бренда
    больше не называют (этикетка сменилась или реестр опроверг пару). Утверждение остаётся историей; бренд без строк
    полки не проверяется."""
    return (c["source_kind"] in ("retailer", "registry") and c["relation"] == "manufacturer"
            and c["subject"] in makers and c["object"] not in makers[c["subject"]])


def build_edges(claims: list[dict], *, retailer_refs: frozenset[str] = frozenset(),
                confirm_tm: bool = True, inactive_marks: frozenset[str] = frozenset(),
                makers: dict[str, frozenset[str]] | None = None,
                consolidation=None) -> list[Edge]:
    """makers — текущие производители по этикеткам (shelf_makers); None — без этой проверки."""
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for c in _live(claims):
        if makers is not None and _stale_label(c, makers):
            continue  # на этикетке теперь другой производитель
        groups[(c["subject"], c["relation"], c["object"])].append(c)
    edges = []
    for (subject, relation, obj), evidence in groups.items():
        rank = max(LEVEL_RANK[KIND_LEVEL[c["source_kind"]]] for c in evidence)
        strongest = [c for c in evidence if LEVEL_RANK[KIND_LEVEL[c["source_kind"]]] == rank]
        level = _level(strongest)
        numeric = [c for c in strongest if c["share_exact"] is not None]
        share = store.document_share(c["share_exact"] for c in numeric)
        if numeric and share is None and relation in OWNERSHIP:
            level = "unconfirmed"
        elif level == "press" and len({c["publisher"] for c in numeric}) < 2:
            share = None
        best = max(strongest, key=_source_version)
        strongest += [c for c in evidence if LEVEL_RANK[KIND_LEVEL[c["source_kind"]]] < rank
                      and store.same_share(c["share_exact"], share)]
        edges.append(Edge(subject, relation, obj, share, best["share_min"], best["share_max"],
                          best["valid_from"], level, tuple(sorted({e["source_id"] for e in strongest})),
                          max(e["retrieved_at"] for e in strongest)))
    edges = _apply_precedence(edges)
    active = [e for e in edges if e.relation != "uses_trademark" or e.object not in inactive_marks]
    historic = [replace(e, level="unconfirmed") for e in edges
                if e.relation == "uses_trademark" and e.object in inactive_marks]
    return _confirm_trademark_links(active, retailer_refs, confirm_tm,
                                    consolidation(edges) if consolidation else ()) + historic


def consolidated(con: sqlite3.Connection, edges: list[Edge],
                 pages: list[owner_pages.OwnerPage]) -> frozenset[tuple[str, str]]:
    """Звенья «дочернее юрлицо → группа» по спискам дочерних компаний из годовых отчётов групп (записи owner-pages
    с subsidiary_of): группа включает такое юрлицо в свою отчётность целиком, поэтому звено — контроль и при доле
    не больше половины (решение владельца 2026-10-13). Считается только звено, опубликованное по самой этой
    странице; та же доля из другого источника контроля не даёт."""
    declarations = [p for p in pages if p.subsidiary_of]
    if not declarations:
        return frozenset()
    urls = dict(con.execute("SELECT id, url FROM source WHERE kind = 'company_report'").fetchall())
    listed = {}
    for page in declarations:
        name, country = page.subsidiary_of
        if country == "RU":
            candidates = [oid for oid, registered in con.execute("SELECT id, name FROM org WHERE kind = 'ru'")
                          if match_key(org_query(registered)) == match_key(org_query(name))]
        else:
            candidates = store.foreign_org_matches(con, name, country)
            if not candidates:
                candidates = [store.foreign_org_id(country=country, name=name)]
        if len(candidates) == 1:
            listed[(f"org:{page.org}", page.url)] = f"org:{candidates[0]}"
    return frozenset((e.subject, e.object) for e in edges if e.relation == "owner"
                     and any(listed.get((e.subject, urls.get(sid))) == e.object for sid in e.source_ids))


def snapshot_consolidated(con, edges, stats, settings, pages=None) -> frozenset[tuple[str, str]]:
    """Сохранённое решение, включая пустое. Только для старых сборок восстанавливаем его по страницам групп."""
    if "consolidated" in stats:
        return frozenset(map(tuple, stats["consolidated"]))
    return consolidated(con, edges, pages if pages is not None else owner_pages.load(settings.owner_pages_path))


def _control_candidates(own: list[Edge], ref: str, controlled: Collection[tuple[str, str]]) -> set[str]:
    return {e.object for e in own if e.relation == "owner" and e.level != "unconfirmed"
            and ((e.share_exact is not None and e.share_exact > 50) or (ref, e.object) in controlled)}


def control_conflict(by_subject: dict[str, list[Edge]], ref: str,
                     controlled: Collection[tuple[str, str]] = ()) -> bool:
    """Источники называют у ref разных контролирующих владельцев: цепочка на нём остановлена (controlling → None), и
    это противоречие, а не совместное владение."""
    return len(_control_candidates(by_subject.get(ref, []), ref, controlled)) > 1


def _other_holder(e: Edge) -> bool:
    """Конец цепочки — сведения о других участниках: с долей больше 0, а без доли — не из FILLABLE (физлица,
    государство, фонд, скрытые сведения, биржа). Явная доля 0 участника не называет."""
    if e.relation != "chain_end":
        return False
    return e.share_exact > 0 if e.share_exact is not None else e.object not in FILLABLE


def _direct(by_subject: dict[str, list[Edge]], ref: str,
            controlled: Collection[tuple[str, str]] = ()) -> str | None:
    """Владелец, который контролирует ref: доля больше половины или звено consolidated() (controlled — контроль по
    отчёту группы, а не по доле). Два разных таких владельца — противоречие источников: None, цепочка здесь
    останавливается, порядок строк ничего не решает. Без доли контролирует только единственный подтверждённый
    владелец, если других участников (_other_holder) нет."""
    own = by_subject.get(ref, [])
    candidates = _control_candidates(own, ref, controlled)
    if candidates:
        return candidates.pop() if len(candidates) == 1 else None
    owners = [e for e in own if e.relation == "owner" and e.level != "unconfirmed"]
    if len(owners) == 1 and owners[0].share_exact is None and not any(_other_holder(e) for e in own):
        return owners[0].object
    return None


def combined_control(by_subject, ref, controlled=()) -> tuple[str | None, list[Edge]]:
    """Сумма голосов прямых участников под общим контролем. Каждая ветвь учитывается один раз."""
    memo = {}
    visiting = set()

    def route(node):
        if node in visiting or len(visiting) > MAX_DEPTH or control_conflict(by_subject, node, controlled):
            return None
        if node in memo:
            return memo[node]
        visiting.add(node)
        parent = _direct(by_subject, node, controlled)
        if parent:
            links = [e for e in by_subject[node] if e.relation == "owner" and e.object == parent]
        else:
            parent, links = combine(node)
        tail = route(parent) if parent else []
        visiting.remove(node)
        memo[node] = [(node, links), *tail] if tail is not None else None
        return memo[node]

    def combine(node):
        stakes = [e for e in by_subject.get(node, []) if e.relation == "owner" and e.level != "unconfirmed"
                  and e.share_exact and e.share_exact > 0]
        if len(stakes) < 2 or not 50 < sum(e.share_exact for e in stakes) <= 100:
            return None, []
        votes, paths = defaultdict(float), defaultdict(list)
        for stake in stakes:
            links = [stake]
            for group, parents in route(stake.object) or []:
                votes[group] += stake.share_exact
                paths[group].extend(links)
                links.extend(parents)
        winners = [group for group, share in votes.items() if share > 50]
        if not winners:
            return None, []
        group = min(winners, key=lambda g: (len(paths[g]), g))
        return group, list(dict.fromkeys(paths[group]))

    if control_conflict(by_subject, ref, controlled) or _direct(by_subject, ref, controlled):
        return None, []
    visiting.add(ref)
    return combine(ref)


def controlling(by_subject: dict[str, list[Edge]], ref: str,
                controlled: Collection[tuple[str, str]] = (), combined: dict | None = None) -> str | None:
    parent = _direct(by_subject, ref, controlled)
    if parent:
        return parent
    return combined.get(ref) if combined is not None else combined_control(by_subject, ref, controlled)[0]


def walk_up(by_subject: dict[str, list[Edge]], start: str,
            controlled: Collection[tuple[str, str]] = ()) -> list[str]:
    return ownership_path(by_subject, start, controlled)[0]


def ownership_path(by_subject: dict[str, list[Edge]], start: str,
                   controlled: Collection[tuple[str, str]] = (), combined: dict | None = None) -> tuple[list[str], str | None]:
    path, seen = [start], {start}
    while len(path) <= MAX_DEPTH:
        nxt = controlling(by_subject, path[-1], controlled, combined)
        if nxt is None:
            return path, None
        if nxt in seen:
            return path, "cycle"
        path.append(nxt)
        seen.add(nxt)
    return path, "depth_limit"


def brand_starts(by_subject: dict[str, list[Edge]], brand_ref: str) -> tuple[str, list[str]]:
    own = by_subject.get(brand_ref, [])
    marks = [e.object for e in own if e.relation == "uses_trademark" and e.level != "unconfirmed"]
    holders = sorted({h.object for tm in marks for h in by_subject.get(tm, []) if h.confirmed_holder})
    if holders:
        return "trademark", holders
    makers = sorted({e.object for e in own if e.relation == "manufacturer" and e.level != "unconfirmed"})
    if makers:
        return "manufacturer", makers
    return "none", []


def top_owners(edges: list[Edge], controlled: Collection[tuple[str, str]] = (),
               combined: dict | None = None) -> dict[str, tuple[str, list[str]]]:
    by_subject = index(edges)
    result = {}
    for brand in sorted({e.subject for e in edges if e.subject.startswith("brand:")}):
        kind, starts = brand_starts(by_subject, brand)
        paths = (ownership_path(by_subject, s, controlled, combined) for s in starts)
        result[brand] = (kind, sorted({path[-1] for path, end in paths if end is None}))
    return result


def latest_ok_build(con: sqlite3.Connection) -> int | None:
    row = con.execute("SELECT id FROM build WHERE status = 'ok' ORDER BY id DESC LIMIT 1").fetchone()
    return int(row[0]) if row else None


def load_build_edges(con: sqlite3.Connection, build_id: int) -> list[Edge]:
    rows = con.execute("SELECT * FROM published_edge WHERE build_id = ?", (build_id,))
    return [Edge(r["subject"], r["relation"], r["object"], r["share_exact"], r["share_min"], r["share_max"],
                 r["valid_from"], r["level"], tuple(json.loads(r["source_ids"])), r["checked_at"]) for r in rows]


def load_build_tops(con: sqlite3.Connection, build_id: int) -> dict[str, tuple[str, list[str]]]:
    rows = con.execute("SELECT brand_id, start_kind, tops FROM top_owner WHERE build_id = ?", (build_id,))
    return {f"brand:{r['brand_id']}": (r["start_kind"], json.loads(r["tops"])) for r in rows}


def diff(prev_edges: dict[str, Edge], new_edges: dict[str, Edge], prev_tops: dict, new_tops: dict) -> list[dict]:
    changes = []
    for key in sorted(new_edges.keys() - prev_edges.keys()):
        changes.append({"entity": f"edge:{key}", "change": "added", "before": None, "after": new_edges[key].level})
    for key in sorted(prev_edges.keys() - new_edges.keys()):
        changes.append({"entity": f"edge:{key}", "change": "removed", "before": prev_edges[key].level, "after": None})
    for key in sorted(prev_edges.keys() & new_edges.keys()):
        a, b = prev_edges[key], new_edges[key]
        if (a.level, a.share_exact) != (b.level, b.share_exact):
            changes.append({"entity": f"edge:{key}", "change": "changed",
                            "before": json.dumps([a.level, a.share_exact]), "after": json.dumps([b.level, b.share_exact])})
    for brand in sorted(set(prev_tops) | set(new_tops)):
        before, after = prev_tops.get(brand, ("none", []))[1], new_tops.get(brand, ("none", []))[1]
        if before != after:
            change = "changed" if before and after else ("added" if after else "removed")
            changes.append({"entity": f"top:{brand}", "change": change, "before": json.dumps(before),
                            "after": json.dumps(after)})
    return changes


def run(con: sqlite3.Connection, settings, *, accept_held: bool = False, reviewed_build: int | None = None) -> BuildResult:
    with tx(con):
        return _run(con, settings, accept_held, reviewed_build)


def _run(con: sqlite3.Connection, settings, accept_held: bool, reviewed_build: int | None) -> BuildResult:
    if reviewed_build is not None:
        latest = con.execute("SELECT id, status FROM build ORDER BY id DESC LIMIT 1").fetchone()
        if latest is None or tuple(latest) != (reviewed_build, "held"):
            raise ValueError(f"сборка {reviewed_build} больше не является последней остановленной сборкой")
    con.execute("SAVEPOINT brand_changes")
    merged = {f"brand:{b}" for b in store.merge_brand_variants(con, settings.brand_variants)}
    split = store.split_namesakes(con, settings.brand_namesakes, settings.section_of)
    # слитый дубль не «потерял владельца», а у разделённых тёзок владелец не сменился — данные исправлены: такие бренды
    # не идут ни в журнал изменений, ни в расчёт предохранителя
    fixed = merged | {f"brand:{b}" for pair in split for b in pair}
    retailer_inns = [inn for inns in settings.retailer_inns.values() for inn in inns]
    retailer_refs = frozenset(f"org:ru:{inn}" for inn in retailer_inns)
    mark_status = {f"tm:{reg_no}": "active" if rospatent.is_current(actual, expiry) else "expired"
                   for reg_no, actual, expiry in con.execute(
        "SELECT reg_no, actual, expiry_date FROM tm_registry WHERE reg_no IN "
        "(SELECT substr(object, 4) FROM claim WHERE relation = 'uses_trademark' UNION "
        "SELECT substr(subject, 4) FROM claim WHERE relation = 'holder')")}
    inactive = frozenset(ref for ref, status in mark_status.items() if status == "expired")
    pages = owner_pages.load(settings.owner_pages_path)
    labels = shelf_makers(con, settings.label_errors, retailer_inns)
    for old, _ in store.namesake_pairs(con):
        labels.setdefault(f"brand:{old}", frozenset())
    edges = build_edges(load_claims(con), retailer_refs=retailer_refs, confirm_tm=settings.trademark_web_confirm,
                         inactive_marks=inactive, makers=labels,
                         consolidation=lambda candidates: consolidated(con, candidates, pages))
    controlled = consolidated(con, edges, pages)
    by_subject = index(edges)
    combined = {ref: group for ref in by_subject if (group := combined_control(by_subject, ref, controlled)[0])}
    tops = top_owners(edges, controlled, combined)
    # юрлица, где источники называют разных контролирующих владельцев: цепочка на них остановлена
    conflicts = sum(1 for ref in by_subject if control_conflict(by_subject, ref, controlled))
    new_edges = {e.key: e for e in edges}
    ratio_shelf = ratio_assignment = 0.0
    changes, ratio_top, ratio_removed, held = [], 0.0, 0.0, False
    prev_id = latest_ok_build(con)
    if prev_id is not None:
        prev_edges = {e.key: e for e in load_build_edges(con, prev_id)}
        prev_tops = load_build_tops(con, prev_id)
        # тёзка, которого нет в прошлой принятой сборке, отделён после неё — так и в сборке, которую остановил
        # предохранитель, а потом приняли (accept-held): деление уже записано, и split пуст
        fixed |= {f"brand:{b}" for pair in store.namesake_pairs(con) if f"brand:{pair[1]}" not in prev_tops
                  for b in pair}
        changes = [c for c in diff(prev_edges, new_edges, prev_tops, tops)
                   if c["entity"].split(":", 1)[1].split("|")[0] not in fixed]
        common = [b for b, (_, t) in prev_tops.items() if t and b not in fixed]
        changed = [b for b in common if prev_tops[b][1] != tops.get(b, ("none", []))[1]]
        ratio_top = len(changed) / len(common) if common else 0.0
        removed = [k for k in prev_edges.keys() - new_edges.keys() if k.split("|")[0] not in fixed]
        ratio_removed = len(removed) / len(prev_edges) if prev_edges else 0.0
        weights = dict(con.execute("SELECT 'brand:' || brand_id, count(*) FROM shelf_item "
                                   "WHERE observed_at >= ? GROUP BY brand_id", (shelf_cutoff(con),)))
        total = sum(weights.get(b, 0) for b in common)
        ratio_shelf = sum(weights.get(b, 0) for b in changed) / total if total else 0.0
        assigned = defaultdict(int)
        for brand, (_, before) in prev_tops.items():
            if not before and brand not in fixed:
                for top in tops.get(brand, ("none", []))[1]:
                    assigned[top] += 1
        ratio_assignment = max(assigned.values(), default=0) / max(1, len(prev_tops))
        big_enough = len(prev_tops) >= settings.breaker_min_brands
        held = (big_enough and not accept_held
                and (ratio_top > settings.breaker_ratio or ratio_removed > settings.breaker_ratio
                     or ratio_shelf > settings.breaker_shelf_ratio
                     or ratio_assignment > settings.breaker_assignment_ratio))
    if reviewed_build is not None:
        reviewed = {e.key: e for e in load_build_edges(con, reviewed_build)}
        original_tops = load_build_tops(con, reviewed_build)
        saved = json.loads(con.execute("SELECT stats FROM build WHERE id = ?", (reviewed_build,)).fetchone()[0])
        held = (reviewed != new_edges or original_tops != tops
                or saved.get("combined_control", {}) != combined
                or saved.get("consolidated") != [list(pair) for pair in sorted(controlled)]
                or saved.get("mark_status") != mark_status)
    status = "held" if held else "ok"
    stats = {"brands": len(tops), "with_owner": sum(1 for _, t in tops.values() if t), "edges": len(edges),
             "edge_keys_sha256": hashlib.sha256("\n".join(sorted(new_edges)).encode("utf-8")).hexdigest(),
             "ratio_shelf": round(ratio_shelf, 4), "ratio_assignment": round(ratio_assignment, 4),
             "ratio_top": round(ratio_top, 4), "ratio_removed": round(ratio_removed, 4), "changes": len(changes),
             "brands_merged": len(merged), "brands_split": len(split), "control_conflicts": conflicts,
             "combined_control": combined, "consolidated": sorted(controlled), "mark_status": mark_status}
    if held:
        con.execute("ROLLBACK TO brand_changes")
    con.execute("RELEASE brand_changes")
    with tx(con):
        build_id = con.execute("INSERT INTO build(created_at, status, stats) VALUES (?, ?, ?)",
                               (clock.now_iso(), status, json.dumps(stats))).lastrowid
        con.executemany(
            "INSERT INTO published_edge(build_id, subject, relation, object, share_exact, share_min, share_max, "
            "valid_from, level, source_ids, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(build_id, e.subject, e.relation, e.object, e.share_exact, e.share_min, e.share_max, e.valid_from,
              e.level, json.dumps(list(e.source_ids)), e.checked_at) for e in edges])
        con.executemany("INSERT INTO top_owner(build_id, brand_id, start_kind, tops) VALUES (?, ?, ?, ?)",
                        [(build_id, b.split(":", 1)[1], kind, json.dumps(t)) for b, (kind, t) in tops.items()])
        con.executemany("INSERT INTO change_log(build_id, entity, change, before, after) VALUES (?, ?, ?, ?, ?)",
                        [(build_id, c["entity"], c["change"], c["before"], c["after"]) for c in changes])
    return BuildResult(int(build_id), status, stats, changes)
