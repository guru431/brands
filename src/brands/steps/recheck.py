"""Срочная перепроверка звеньев по жалобам (спецификация 2б, 7.5). Каждое утверждение звена проверяется тем же
кодом, что его собрал; итог — строка claim_check. «Источник недоступен» звено не снимает, сама жалоба — тоже."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from urllib.parse import urlsplit

from brands import clock, makers, notify, ocr, owner_pages, resolve, store
from brands.db import tx
from brands.evidence import mentions_any
from brands.http import FetchError, RobotsDenied
from brands.llm import LlmError
from brands.norm import match_key, org_query
from brands.sources import fsa, magnit, rospatent
from brands.sources.egrul import EgrulError, EgrulLimit
from brands.sources.girbo import PUBLISHER as GIRBO, GirboError
from brands.steps import foreign, gaps, girbo, manufacturers, owners, reports, shelf

CONFIRMED, REFUTED, UNAVAILABLE = "confirmed", "refuted", "unavailable"


def _source(con: sqlite3.Connection, claim: dict) -> sqlite3.Row:
    return con.execute("SELECT * FROM source WHERE id = ?", (claim["source_id"],)).fetchone()


def _same_claim(con: sqlite3.Connection, claim: dict, source_id: int) -> bool:
    row = con.execute("SELECT share_exact FROM claim WHERE subject = ? AND relation = ? AND object = ? AND source_id = ?",
                      (claim["subject"], claim["relation"], claim["object"], source_id)).fetchone()
    return row is not None and store.same_share(row["share_exact"], claim["share_exact"])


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
    return REFUTED, f"свежая выписка ЕГРЮЛ не подтверждает связь с прежней долей (источник {source_id})"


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
    if row is None:
        return UNAVAILABLE, "знака нет в загруженном реестре Роспатента"
    if not rospatent.is_current(row["actual"], row["expiry_date"]) or row["holder_is_person"]:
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
    if item is None and (match := magnit._PRODUCT_PATH.fullmatch(urlsplit(url).path)):
        item = con.execute("SELECT * FROM shelf_item WHERE retailer = 'magnit' AND sku = ?", (match[1],)).fetchone()
    if item is None:
        return UNAVAILABLE, "карточки товара больше нет в данных полки"
    counts = {"products": 0, "skipped": 0, "brands_new": 0}
    status = shelf.read_product(con, ctx.http, ctx.settings, ctx.settings.magnit_shops[0], urlsplit(item["url"]).path,
                       item["category_id"], counts, max_age_days=0, on_shelf=False, expected_sku=item["sku"])
    if status in ("skipped", "replaced"):
        with tx(con):
            con.execute("UPDATE shelf_item SET manufacturer_norm = NULL, manufacturer_raw = NULL "
                        "WHERE retailer = ? AND sku = ? AND source_id = ?",
                        (item["retailer"], item["sku"], item["source_id"]))
        if status == "skipped":
            return REFUTED, "в карточке больше нет марки"
        return REFUTED, "по адресу карточки теперь опубликован другой товар"
    if not counts["products"]:
        return UNAVAILABLE, "карточка товара не открылась"
    now = con.execute("SELECT manufacturer_norm, brand_id FROM shelf_item WHERE retailer = ? AND sku = ?",
                      (item["retailer"], item["sku"])).fetchone()
    if now and f"brand:{now['brand_id']}" != claim["subject"]:
        return REFUTED, "карточка товара теперь называет другую марку"
    retailer_inns = [inn for inns in ctx.settings.retailer_inns.values() for inn in inns]
    org = makers.label_orgs(con, retailer_inns).get((claim["subject"].removeprefix("brand:"), now[0] if now else None))
    if org and f"org:{org}" == claim["object"]:  # юрлицо пары — по тому же правилу, что у сборки
        return CONFIRMED, "карточка товара называет того же производителя"
    return REFUTED, "карточка товара называет другого производителя"


def _declarations(con, claim, ctx):
    """Утверждение из реестра деклараций: держится, пока пара ещё на полке (карточка, перечитанная по жалобе, могла
    назвать другого производителя) и её сверка (maker_check) называет то же юрлицо по декларации самой пары."""
    marks = ", ".join("?" * len(makers.REGISTRY))
    row = con.execute(f"SELECT k.decl_no FROM maker_check k JOIN shelf_item s ON s.brand_id = k.brand_id "
                      f"AND s.manufacturer_norm = k.name_norm WHERE k.brand_id = ? AND 'org:' || k.org_id = ? "
                      f"AND k.source_id = ? AND k.outcome IN ({marks}) LIMIT 1",
                      (claim["subject"].removeprefix("brand:"), claim["object"], claim["source_id"],
                       *makers.REGISTRY)).fetchone()
    if row:
        return CONFIRMED, f"сверка с реестром деклараций подтверждает пару ({row[0]})"
    return REFUTED, "сверка с реестром деклараций пару больше не подтверждает"


def _owner_page(con, claim, ctx) -> owner_pages.OwnerPage | None:
    """Запись owner-pages.toml этого юрлица с адресом источника: из неё pdf_pages, text_from, own_site и
    subsidiary_of."""
    key = (claim["subject"][4:], _source(con, claim)["url"])
    if not hasattr(ctx, "_owner_pages"):
        ctx._owner_pages = {(p.org, p.url): p for p in owner_pages.load(ctx.settings.owner_pages_path)}
    return ctx._owner_pages.get(key)


def _page_text(page: owner_pages.OwnerPage, ctx) -> str | None:
    """Страница-источник заново, напрямую и без кеша; не получена — None (звено не снимается)."""
    try:
        return gaps.page_text(ctx.http, page.url, page.pdf_pages, page.text_from) or None
    except (gaps.PageError, RobotsDenied):
        return None


def _share_detail(where: str, found: float | None, was: float | None) -> str:
    if found is None:
        return f"доля {where} не указана (была {was:g}%)"
    return f"доля {where} — {found:g}%" + (f" вместо {was:g}%" if was is not None else ", прежде не указана")


def _known(con: sqlite3.Connection, url: str, content: bytes) -> bool:
    """Такое содержимое по адресу уже записано: add_source вернул бы прежний источник и сдвинул его retrieved_at — а
    это сняло бы прежние опровержения других утверждений того же источника (load_claims)."""
    return con.execute("SELECT 1 FROM source WHERE url = ? AND content_sha256 = ?",
                       (url, hashlib.sha256(content).hexdigest())).fetchone() is not None


def _resolve_ru(con, ctx):
    return lambda name: manufacturers.exact_org(con, ctx.egrul, name)  # как в cli.step_gaps и cli.step_girbo


def _record_page(con, org, page: owner_pages.OwnerPage, text: str, accepted, ctx) -> str:
    """Доля на странице другая: изменённая страница — новая версия источника, её утверждения вытесняют прежние
    (resolve.current_claims), ночная сборка пересоберёт контроль. Текст прежний — только опровержение."""
    if _known(con, page.url, gaps.page_content(con, page, text)):
        return "текст страницы прежний — новое утверждение не записано"
    try:
        written = gaps.save(con, org, page, text, accepted, _resolve_ru(con, ctx))
    except EgrulLimit:
        raise
    except EgrulError:
        return "новая версия страницы не записана: ЕГРЮЛ недоступен"
    return f"по новой версии страницы записано утверждений: {written}"


def _page_shares(claim: dict, keys: set[str], accepted, country: str | None = None) -> list[float | None]:
    """Доли записей страницы, которые дали бы то же отношение при сборе (gaps._write); у биржи доли нет."""
    shares = []
    for x in gaps.aggregate_ends(accepted):
        if claim["relation"] == "chain_end" and claim["object"] == "end:public_company" and x.relation == "listed":
            shares.append(None)
        elif (x.relation == "owner" and x.object_type in ("state", "fund")
              and claim["relation"] == "chain_end" and claim["object"] == f"end:{x.object_type}"):
            shares.append(x.share)
        if (claim["relation"] == "owner" and x.relation == "owner" and match_key(org_query(x.object_name)) in keys
                and (not x.object_country or not country or x.object_country == country)
                and (not x.date or x.date <= clock.today().isoformat())):
            shares.append(x.share)
    return shares


def _clear_mismatch(claim, mismatch, tail, names):
    if not mismatch or mismatch[0] is None or claim["share_exact"] is None:
        return False
    # В другой части отчёта та же компания может фигурировать с другой долей.
    for match in re.finditer(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:%|percent|процент)", tail, re.I):
        if not store.same_share(float(match[1].replace(",", ".")), mismatch[0]):
            if mentions_any(tail[max(0, match.start() - 150):match.end() + 150], names):
                return False
    return True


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
    target = con.execute("SELECT name, name_en, country FROM org WHERE 'org:' || id = ?", (claim["object"],)).fetchone()
    if claim["relation"] == "owner" and target is None:  # сравнить не с чем — это не опровержение
        return UNAVAILABLE, "юрлица-владельца нет в базе"
    # при сборе российский владелец ищется по названию без ОПФ (manufacturers.exact_org) — так и сравниваем
    keys = {match_key(org_query(n)) for n in (target["name"], target["name_en"]) if n} if target else set()
    mismatch = None  # последнее чтение, где отношение есть, а доля другая: (доля, принятые записи)
    for _ in range(gaps.ATTEMPTS):  # долю LLM то называет, то пропускает — расхождение перечитывается
        try:  # те же вопросы LLM и правила приёма, что при сборе: владелец из записи файла, повтор при пересказе
            accepted, rejected = gaps.extract(ctx.llm, org, page, text, names)
        except LlmError as exc:  # в тексте ошибки бывает ответ модели — а в нём имена людей со страницы
            return UNAVAILABLE, f"LLM: {type(exc).__name__}"
        shares = _page_shares(claim, keys, accepted, target["country"] if target else None)
        if any(store.same_share(s, claim["share_exact"]) for s in shares):
            return CONFIRMED, "страница по-прежнему это подтверждает"
        if shares:
            share = store.document_share(shares)
            if share is None and any(s is not None for s in shares):
                return UNAVAILABLE, "в одном документе разные доли"
            if mismatch and not store.same_share(mismatch[0], share):
                return UNAVAILABLE, "при повторном чтении доли не совпали"
            mismatch = share, accepted
        elif mismatch is None:
            if rejected and not accepted:
                return UNAVAILABLE, "извлечённые сведения требуют повторной проверки цитаты"
            break  # отношения на странице нет — перечитывать нечего
    if target:
        names += [target[k] for k in ("name", "name_en") if target[k]]
    if len(text) > gaps.MAX_TEXT and not _clear_mismatch(claim, mismatch, text[gaps.MAX_TEXT:], names):
        return UNAVAILABLE, "страница прочитана частично"
    if mismatch:  # отношение страница подтверждает, долю — нет: это её слово, а не заглушка без названия
        return REFUTED, (_share_detail("на странице", mismatch[0], claim["share_exact"]) + "; "
                         + _record_page(con, org, page, text, mismatch[1], ctx))
    if not named:
        return UNAVAILABLE, "на странице нет названия юрлица"
    return REFUTED, "страница больше этого не подтверждает"


def _girbo_shares(claim: dict, target, holders) -> list[float | None]:
    """Доли записей, которые дали бы то же отношение при сборе (girbo.write): тот же конец цепочки по тем же правилам
    ролей (доля — из chain_ends) или тот же прямой акционер — по ИНН из цитаты либо по названию без ОПФ (доля — из
    цитаты, quoted_share). Пусто — отношения в записях нет."""
    if claim["relation"] == "chain_end":
        return [share for code, _, share in girbo.chain_ends(holders) if code == claim["object"][4:]]
    keys = {match_key(org_query(n)) for n in (target["name"], target["name_en"]) if n}
    return [girbo.quoted_share(h) for h in holders if h.role == "direct" and h.object_type == "company"
            and (not h.object_country or not target["country"] or h.object_country == target["country"])
            and (girbo.quoted_inn(h) == target["inn"] if girbo.quoted_inn(h) and target["inn"]
                 else match_key(org_query(h.object_name)) in keys)]


def _record_girbo(con, org, source: sqlite3.Row, pdf: bytes, accepted, ctx) -> str:
    """Доля в пояснениях другая: другой документ по тому же адресу — новый снимок ГИР БО (resolve.current_claims),
    его записи пишутся, как при сборе (girbo.write). Документ прежний — только опровержение."""
    if _known(con, source["url"], pdf):
        return "документ прежний — новое утверждение не записано"
    try:
        ru_targets = girbo.resolve_targets(con, accepted, _resolve_ru(con, ctx))
        with tx(con):  # копии нет: в source — адрес PDF и sha256 его байтов
            source_id = store.add_source(con, url=source["url"], kind="company_report", publisher=GIRBO, content=pdf,
                                         published_at=source["published_at"])
            written = girbo.write(con, org["id"], accepted, source_id, ru_targets.get,
                                  dict.fromkeys(girbo.COUNTS, 0))
    except EgrulLimit:
        raise
    except EgrulError:
        return "новый документ не записан: ЕГРЮЛ недоступен"
    return f"по новому документу записано утверждений: {written}"


def _girbo(con, claim, ctx):
    """Пояснения ГИР БО по жалобе (спецификация 2Б, 6.2): тот же документ заново — текст, распознавание, извлечение,
    приём. Документ не получен или LLM не ответила — звено остаётся."""
    org = con.execute("SELECT * FROM org WHERE id = ?", (claim["subject"][4:],)).fetchone()
    target = (con.execute("SELECT name, name_en, inn, country FROM org WHERE 'org:' || id = ?", (claim["object"],)).fetchone()
              if claim["relation"] == "owner" else None)
    if org is None or (claim["relation"] == "owner" and target is None):
        return UNAVAILABLE, "юрлица нет в базе"
    source = _source(con, claim)
    try:
        text, pdf, _ = girbo.read_text(ctx.girbo, source["url"], ctx.settings)
    except (GirboError, ocr.OcrError) as exc:
        return UNAVAILABLE, f"пояснения ГИР БО: {exc}"
    mismatch = None  # последнее чтение, где отношение есть, а доля другая: (доля, принятые записи)
    for _ in range(girbo.ATTEMPTS):  # долю LLM то называет, то пропускает — расхождение перечитывается
        try:
            found = girbo.extract(ctx.llm, org["name"], text, as_of=source["published_at"])
        except LlmError as exc:  # в тексте ошибки бывает ответ модели — а в нём имена людей
            return UNAVAILABLE, f"LLM: {type(exc).__name__}"
        if found is None:  # при сборе слова о владельцах в этом документе были: не прочитался текст, а не изменился
            return UNAVAILABLE, "в тексте пояснений ГИР БО нет слов о владельцах — документ не прочитан"
        accepted = [h for h in found if girbo.accept(h, text, as_of=source["published_at"])]
        if found and not any(girbo.verify_quote(h.quote, text) for h in found):
            return UNAVAILABLE, "не удалось сверить цитаты пояснений с документом"
        shares = _girbo_shares(claim, target, accepted)
        if any(store.same_share(s, claim["share_exact"]) for s in shares):
            return CONFIRMED, "пояснения ГИР БО по-прежнему это подтверждают"
        if shares:
            share = store.document_share(shares)
            if share is None and any(s is not None for s in shares):
                return UNAVAILABLE, "в одном документе разные доли"
            if mismatch and not store.same_share(mismatch[0], share):
                return UNAVAILABLE, "при повторном чтении доли не совпали"
            mismatch = share, accepted
        elif mismatch is None:
            break  # отношения в пояснениях нет — перечитывать нечего
    tail = "\n".join(girbo.parts(girbo.fragments(text))[girbo.MAX_PARTS:])
    names = [org["name"]] + ([target[k] for k in ("name", "name_en") if target[k]] if target else [])
    if tail and not _clear_mismatch(claim, mismatch, tail, names):
        return UNAVAILABLE, "пояснения прочитаны частично"
    if mismatch:  # отношение есть, доля другая
        return REFUTED, (_share_detail("в пояснениях ГИР БО", mismatch[0], claim["share_exact"]) + "; "
                         + _record_girbo(con, org, source, pdf, mismatch[1], ctx))
    return REFUTED, "пояснения ГИР БО больше этого не подтверждают"


def check_claim(con: sqlite3.Connection, claim: dict, ctx) -> tuple[str, str]:
    relation, kind, publisher = claim["relation"], claim["source_kind"], claim["publisher"]
    if kind == "registry" and publisher == "egrul":
        return _egrul(con, claim, ctx)
    if kind == "registry" and publisher == "gleif":
        return _gleif(con, claim, ctx)
    if kind == "registry" and publisher == fsa.PUBLISHER and relation == "manufacturer":
        return _declarations(con, claim, ctx)
    if relation == "holder":
        return _rospatent(con, claim, ctx)
    if kind == "retailer" and relation == "manufacturer":
        return _retailer(con, claim, ctx)
    if relation in ("owner", "chain_end") and publisher == GIRBO:
        return _girbo(con, claim, ctx)
    if relation in ("owner", "chain_end") and kind in ("press", "company_report"):
        return _press(con, claim, ctx)
    return UNAVAILABLE, "для такого источника перепроверка не предусмотрена"


def _edge_claims(con: sqlite3.Connection, key: str) -> list[dict]:
    """Действующие утверждения звена: текущая версия источника, не опровергнутые перепроверкой."""
    subject, relation, obj = key.split("|", 2)
    return [c for c in resolve.current_claims(resolve.load_claims(con, subject=subject))
            if (c["relation"], c["object"]) == (relation, obj) and c["check_result"] != REFUTED]


def check_edge(con: sqlite3.Connection, key: str, ctx) -> str:
    """Итог звена: подтверждено хотя бы одним утверждением — confirmed; опровергнуто всеми — refuted. Строки
    claim_check и отметка в очереди recheck пишутся одной транзакцией: сбой между ними оставил бы звено в очереди,
    и следующий запуск добавил бы те же строки ещё раз."""
    results = []
    # Сначала обновляем все карточки. Декларация проверяется по уже перечитанным этикеткам.
    claims = _edge_claims(con, key)
    claims.sort(key=lambda c: (c["source_kind"] != "retailer", c["publisher"] == fsa.PUBLISHER))
    for c in claims:
        try:
            results.append((c, *check_claim(con, c, ctx)))
        except EgrulLimit:
            raise
        except Exception as exc:  # сбой источника или данных не должен держать очередь каждую ночь
            # только тип: в тексте исключения бывает содержимое страницы или ответ модели — а в них имена людей
            results.append((c, UNAVAILABLE, f"ошибка перепроверки: {type(exc).__name__}"))
    found = {result for _, result, _ in results}
    edge = CONFIRMED if CONFIRMED in found else REFUTED if found == {REFUTED} else UNAVAILABLE
    now = clock.now_iso()
    with tx(con):
        con.executemany("INSERT INTO claim_check(claim_id, checked_at, result, detail) VALUES (?, ?, ?, ?)",
                        [(c["id"], now, result, detail) for c, result, detail in results])
        con.execute("UPDATE recheck SET done_at = ?, result = ? WHERE edge_key = ?", (now, edge, key))
        con.execute("INSERT INTO recheck_history(edge_key, done_at, result) VALUES (?, ?, ?)", (key, now, edge))
        if edge == REFUTED:
            corrected = bool(_edge_claims(con, key))
            con.execute("INSERT INTO recheck_notice(edge_key, corrected) VALUES (?, ?)", (key, corrected))
            con.execute("INSERT INTO recheck_publication(edge_key, corrected, received_at) VALUES (?, ?, ?)",
                        (key, corrected, now))
    return edge


def run(con: sqlite3.Connection, ctx) -> dict[str, int]:
    counts = {"edges": 0, CONFIRMED: 0, REFUTED: 0, UNAVAILABLE: 0, "stopped": 0}
    queue = [r[0] for r in con.execute("SELECT edge_key FROM recheck WHERE done_at IS NULL "
                                       "ORDER BY requested_at, edge_key LIMIT ?", (ctx.settings.recheck_max,))]
    for key in queue:
        try:
            result = check_edge(con, key, ctx)
        except EgrulLimit:
            counts["stopped"] = 1  # капча: звено остаётся в очереди, следующий запуск начнёт с него
            break
        counts["edges"] += 1
        counts[result] += 1
    _send_notices(con)
    return counts


def _send_notices(con: sqlite3.Connection) -> None:
    channels = notify.delivery_channels()
    for channel in channels:
        pending = con.execute("SELECT id, edge_key, corrected FROM recheck_notice n WHERE NOT EXISTS "
                              "(SELECT 1 FROM recheck_notice_sent d WHERE d.notice_id = n.id AND d.channel = ?) "
                              "ORDER BY id LIMIT 20", (channel,)).fetchall()
        for corrected, title in ((False, "источник больше не подтверждает"),
                                 (True, "доля исправлена по новой версии источника")):
            batch = [r for r in pending if bool(r["corrected"]) == corrected]
            head = f"brands: результаты перепроверки — {title} — {len(batch)}"
            lines = ["• " + reports.describe(con, r["edge_key"]) for r in batch]
            for text, n in reports.messages(head, lines):
                if not n:
                    continue
                ids = [row["id"] for row in batch[:n]]
                if channel == "matrix":
                    sent = notify.send_matrix(text, delivery_id="recheck-" + "-".join(map(str, ids)))
                else:
                    sent = notify.send_telegram(text) if "matrix" in channels else notify.send(text)
                if not sent:
                    break
                with tx(con):
                    con.executemany("INSERT OR IGNORE INTO recheck_notice_sent VALUES (?, ?)",
                                    [(notice_id, channel) for notice_id in ids])
                batch = batch[n:]
    with tx(con):
        con.execute("DELETE FROM recheck_notice WHERE (? = 0 OR id IN "
                    "(SELECT notice_id FROM recheck_notice_sent WHERE channel = 'telegram')) AND (? = 0 OR id IN "
                    "(SELECT notice_id FROM recheck_notice_sent WHERE channel = 'matrix'))",
                    ("telegram" in channels, "matrix" in channels))


def record_publication(con: sqlite3.Connection, build: int, previous: int | None) -> int:
    if previous is None or build == previous:
        return 0
    before, after = ({e.key: (e.level, e.share_exact) for e in resolve.load_build_edges(con, i)}
                     for i in (previous, build))
    changed = []
    for notice_id, key, corrected in con.execute("SELECT id, edge_key, corrected FROM recheck_publication "
                                                 "WHERE published_build IS NULL"):
        if key in before and (key not in after or corrected and before[key] != after[key]):
            changed.append((build, clock.now_iso(), notice_id))
    con.executemany("UPDATE recheck_publication SET published_build = ?, published_at = ? WHERE id = ?", changed)
    return len(changed)
