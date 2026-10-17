"""Срочная перепроверка звеньев по жалобам (спецификация 2б, 7.5). Каждое утверждение звена проверяется тем же
кодом, что его собрал; итог — строка claim_check. «Источник недоступен» звено не снимает, сама жалоба — тоже."""
from __future__ import annotations

import sqlite3
from urllib.parse import urlsplit

from brands import clock, notify, ocr, owner_pages, resolve, store
from brands.db import tx
from brands.evidence import mentions_any
from brands.http import FetchError, RobotsDenied
from brands.llm import LlmError
from brands.norm import match_key, org_query
from brands.sources.egrul import EgrulError, EgrulLimit
from brands.sources.girbo import PUBLISHER as GIRBO, GirboError
from brands.steps import foreign, gaps, girbo, owners, reports, shelf

CONFIRMED, REFUTED, UNAVAILABLE = "confirmed", "refuted", "unavailable"


def _source(con: sqlite3.Connection, claim: dict) -> sqlite3.Row:
    return con.execute("SELECT * FROM source WHERE id = ?", (claim["source_id"],)).fetchone()


def _same_claim(con: sqlite3.Connection, claim: dict, source_id: int) -> bool:
    return con.execute("SELECT 1 FROM claim WHERE subject = ? AND relation = ? AND object = ? AND source_id = ?",
                       (claim["subject"], claim["relation"], claim["object"], source_id)).fetchone() is not None


def _egrul(con, claim, ctx):
    org_id = claim["subject"][4:]
    inn = org_id.split(":", 1)[1]
    try:
        card, copy_bytes = ctx.egrul.company(inn)
    except EgrulLimit:
        raise
    except EgrulError as exc:
        return UNAVAILABLE, str(exc)
    with tx(con):
        source_id = store.add_source(con, url=owners.EGRUL_URL.format(inn=inn), kind="registry", publisher="egrul",
                                     content=copy_bytes)
        store.save_copy(ctx.settings.cache_dir, copy_bytes)
        owners.apply_card(con, org_id, card, source_id)
    if _same_claim(con, claim, source_id):
        return CONFIRMED, f"выписка ЕГРЮЛ, источник {source_id}"
    return REFUTED, f"в свежей выписке ЕГРЮЛ связи нет (источник {source_id})"


def _gleif(con, claim, ctx):
    org = con.execute("SELECT * FROM org WHERE id = ?", (claim["subject"][4:],)).fetchone()
    if org is None:
        return UNAVAILABLE, "юрлица нет в базе"
    try:
        _, source_id = foreign.check_org(con, ctx.gleif, org, {"found": 0, "parents": 0})
    except FetchError as exc:
        return UNAVAILABLE, str(exc)
    if _same_claim(con, claim, source_id):
        return CONFIRMED, f"GLEIF, источник {source_id}"
    return REFUTED, f"в ответе GLEIF связи нет (источник {source_id})"


def _rospatent(con, claim, ctx):
    row = con.execute("SELECT * FROM tm_registry WHERE reg_no = ?", (claim["subject"][3:],)).fetchone()
    if row is None or not row["actual"] or row["holder_is_person"]:
        return REFUTED, "знак не действует по реестру Роспатента"
    found = (f"ru:{row['holder_inn']}" if row["holder_inn"]
             else store.find_org_by_name(con, row["holder_name"] or "", row["holder_country"]))
    if found is None:
        return UNAVAILABLE, "правообладателя из реестра не удалось сопоставить с юрлицом"
    if f"org:{found}" == claim["object"]:
        return CONFIRMED, f"реестр Роспатента, выпуск {row['dataset_version']}"
    return REFUTED, "правообладатель в реестре Роспатента другой"


def _retailer(con, claim, ctx):
    url = _source(con, claim)["url"]
    item = con.execute("SELECT * FROM shelf_item WHERE url = ?", (url,)).fetchone()
    if item is None:
        return UNAVAILABLE, "карточки товара больше нет в данных полки"
    counts = {"products": 0, "skipped": 0, "brands_new": 0}
    shelf.read_product(con, ctx.http, ctx.settings, ctx.settings.magnit_shops[0], urlsplit(url).path,
                       item["category_id"], counts, max_age_days=0, on_shelf=False)
    if not counts["products"]:
        return UNAVAILABLE, "карточка товара не открылась"
    now = con.execute("SELECT manufacturer_norm FROM shelf_item WHERE retailer = ? AND sku = ?",
                      (item["retailer"], item["sku"])).fetchone()
    norms = {r[0] for r in con.execute("SELECT name_norm FROM manufacturer_name WHERE 'org:' || org_id = ?",
                                       (claim["object"],))}
    if now and now[0] in norms:
        return CONFIRMED, "карточка товара называет того же производителя"
    return REFUTED, "карточка товара называет другого производителя"


def _owner_page(con, claim, ctx) -> owner_pages.OwnerPage | None:
    """Запись owner-pages.toml этого юрлица с адресом источника: из неё pdf_pages, text_from, own_site и
    subsidiary_of."""
    key = (claim["subject"][4:], _source(con, claim)["url"])
    return next((p for p in owner_pages.load(ctx.settings.owner_pages_path) if (p.org, p.url) == key), None)


def _page_text(page: owner_pages.OwnerPage, ctx) -> str | None:
    """Страница-источник заново, напрямую и без кеша; не получена — None (звено не снимается)."""
    try:
        return gaps.page_text(ctx.http, page.url, page.pdf_pages, page.text_from) or None
    except (gaps.PageError, RobotsDenied):
        return None


def _press(con, claim, ctx):
    page = _owner_page(con, claim, ctx)
    if page is None:  # без записи не известны ни pdf_pages, ни own_site — чтение могло бы ложно опровергнуть звено
        return UNAVAILABLE, "страницы нет в owner-pages.toml"
    text = _page_text(page, ctx)
    org = con.execute("SELECT * FROM org WHERE id = ?", (claim["subject"][4:],)).fetchone()
    if text is None or org is None:
        return UNAVAILABLE, "страница не получена"
    names = [n for n in (org["name"], org["name_en"]) if n]
    # заглушка с кодом 200 (проверка браузера, стена cookie) не опровергает звено. Свой сайт юрлица называет адрес:
    # подтвердить звено он может и без названия на странице, а опровергнуть — только страница с названием
    named = mentions_any(text, names)
    if not page.own_site and not named:
        return UNAVAILABLE, "на странице нет названия юрлица"
    try:  # те же вопросы LLM и правила приёма, что при сборе: владелец из записи файла, повтор при пересказе
        accepted, _ = gaps.extract(ctx.llm, org, page, text, names)
    except LlmError as exc:  # в тексте ошибки бывает ответ модели — а в нём имена людей со страницы
        return UNAVAILABLE, f"LLM: {type(exc).__name__}"
    target = con.execute("SELECT name, name_en FROM org WHERE 'org:' || id = ?", (claim["object"],)).fetchone()
    if claim["relation"] == "owner" and target is None:  # сравнить не с чем — это не опровержение
        return UNAVAILABLE, "юрлица-владельца нет в базе"
    # при сборе российский владелец ищется по названию без ОПФ (manufacturers.exact_org) — так и сравниваем
    keys = {match_key(org_query(n)) for n in (target or ()) if n}
    for x in accepted:
        if claim["relation"] == "chain_end" and claim["object"] == "end:public_company" and x.relation == "listed":
            return CONFIRMED, "страница по-прежнему это подтверждает"
        if claim["relation"] == "chain_end" and claim["object"] == f"end:{x.object_type}":
            return CONFIRMED, "страница по-прежнему это подтверждает"
        if claim["relation"] == "owner" and x.relation == "owner" and match_key(org_query(x.object_name)) in keys:
            return CONFIRMED, "страница по-прежнему это подтверждает"
    if not named:
        return UNAVAILABLE, "на странице нет названия юрлица"
    return REFUTED, "страница больше этого не подтверждает"


def _girbo_confirms(claim: dict, target, holders) -> bool:
    """Эти записи дали бы то же звено при сборе (girbo.write): тот же конец цепочки по тем же правилам ролей или
    тот же прямой акционер — по ИНН из цитаты либо по названию без ОПФ."""
    if claim["relation"] == "chain_end":
        return claim["object"][4:] in {code for code, _, _ in girbo.chain_ends(holders)}
    keys = {match_key(org_query(n)) for n in (target["name"], target["name_en"]) if n}
    return any(h.role == "direct" and h.object_type == "company"
               and ((target["inn"] and girbo.quoted_inn(h) == target["inn"])
                    or match_key(org_query(h.object_name)) in keys) for h in holders)


def _girbo(con, claim, ctx):
    """Пояснения ГИР БО по жалобе (спецификация 2Б, 6.2): тот же документ заново — текст, распознавание, извлечение,
    приём. Документ не получен или LLM не ответила — звено остаётся."""
    org = con.execute("SELECT * FROM org WHERE id = ?", (claim["subject"][4:],)).fetchone()
    target = (con.execute("SELECT name, name_en, inn FROM org WHERE 'org:' || id = ?", (claim["object"],)).fetchone()
              if claim["relation"] == "owner" else None)
    if org is None or (claim["relation"] == "owner" and target is None):
        return UNAVAILABLE, "юрлица нет в базе"
    try:
        text, _, _ = girbo.read_text(ctx.girbo, _source(con, claim)["url"], ctx.settings)
        found = girbo.extract(ctx.llm, org["name"], text)
    except (GirboError, ocr.OcrError) as exc:
        return UNAVAILABLE, f"пояснения ГИР БО: {exc}"
    except LlmError as exc:  # в тексте ошибки бывает ответ модели — а в нём имена людей
        return UNAVAILABLE, f"LLM: {type(exc).__name__}"
    if found is None:  # при сборе слова о владельцах в этом документе были: не прочитался текст, а не изменился
        return UNAVAILABLE, "в тексте пояснений ГИР БО нет слов о владельцах — документ не прочитан"
    accepted = [h for h in found if girbo.accept(h, text)]
    if _girbo_confirms(claim, target, accepted):
        return CONFIRMED, "пояснения ГИР БО по-прежнему это подтверждают"
    return REFUTED, "пояснения ГИР БО больше этого не подтверждают"


def check_claim(con: sqlite3.Connection, claim: dict, ctx) -> tuple[str, str]:
    relation, kind, publisher = claim["relation"], claim["source_kind"], claim["publisher"]
    if kind == "registry" and publisher == "egrul":
        return _egrul(con, claim, ctx)
    if kind == "registry" and publisher == "gleif":
        return _gleif(con, claim, ctx)
    if relation == "holder":
        return _rospatent(con, claim, ctx)
    if kind == "retailer" and relation == "manufacturer":
        return _retailer(con, claim, ctx)
    if relation in ("owner", "chain_end") and publisher == GIRBO:
        return _girbo(con, claim, ctx)
    if relation in ("owner", "chain_end") and kind in ("press", "company_report"):
        return _press(con, claim, ctx)
    return UNAVAILABLE, "для такого источника перепроверка не предусмотрена"


def check_edge(con: sqlite3.Connection, key: str, ctx) -> str:
    """Итог звена: подтверждено хотя бы одним утверждением — confirmed; опровергнуто всеми — refuted. Строки
    claim_check и отметка в очереди recheck пишутся одной транзакцией: сбой между ними оставил бы звено в очереди,
    и следующий запуск добавил бы те же строки ещё раз."""
    subject, relation, obj = key.split("|", 2)
    claims = [c for c in resolve.current_claims(resolve.load_claims(con, subject=subject))
              if (c["relation"], c["object"]) == (relation, obj) and c["check_result"] != REFUTED]
    results = []
    for c in claims:
        try:
            results.append((c, *check_claim(con, c, ctx)))
        except EgrulLimit:
            raise
        except Exception as exc:  # сбой источника или данных не должен держать очередь каждую ночь
            results.append((c, UNAVAILABLE, f"ошибка перепроверки: {type(exc).__name__}: {exc}"))
    found = {result for _, result, _ in results}
    edge = CONFIRMED if CONFIRMED in found else REFUTED if found == {REFUTED} else UNAVAILABLE
    now = clock.now_iso()
    with tx(con):
        con.executemany("INSERT INTO claim_check(claim_id, checked_at, result, detail) VALUES (?, ?, ?, ?)",
                        [(c["id"], now, result, detail) for c, result, detail in results])
        con.execute("UPDATE recheck SET done_at = ?, result = ? WHERE edge_key = ?", (now, edge, key))
    return edge


def run(con: sqlite3.Connection, ctx) -> dict[str, int]:
    counts = {"edges": 0, CONFIRMED: 0, REFUTED: 0, UNAVAILABLE: 0, "stopped": 0}
    queue = [r[0] for r in con.execute("SELECT edge_key FROM recheck WHERE done_at IS NULL "
                                       "ORDER BY requested_at, edge_key LIMIT ?", (ctx.settings.recheck_max,))]
    removed = []
    for key in queue:
        try:
            result = check_edge(con, key, ctx)
        except EgrulLimit:
            counts["stopped"] = 1  # капча: звено остаётся в очереди, следующий запуск начнёт с него
            break
        counts["edges"] += 1
        counts[result] += 1
        if result == REFUTED:
            removed.append(key)
    if removed:
        notify.send(f"brands: по сообщениям перепроверено звеньев — {counts['edges']}, источник больше не "
                    f"подтверждает — {len(removed)} (снимутся этой ночью):\n"
                    + "\n".join("• " + reports.describe(con, k) for k in removed))
    return counts
