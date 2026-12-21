"""Синтетические ответы источников по документированным схемам.

С реальностью совпадают только ИНН 7701215046 и рег. № 58229906 (ООО «Мултон Партнерс» и его участник,
ЕГРЮЛ на 08.10.2026). Номера знаков 9990xx, ОГРН и LEI выдуманы.
"""
import csv
import dataclasses
import io
import json
from pathlib import Path

from brands import clock, store
from brands.norm import match_key, org_query
from brands.sources import fsa
from brands.sources.gleif import LeiRecord

# Строки, которых не должно быть ни в базе, ни в выгрузках (физлица из синтетических ответов).
PERSON_STRINGS = ["Иванов Иван Иванович", "770000000001", "Петров Пётр Петрович", "500000000001",
                  "Сидоров Сидор", "Жан Дюпон"]

ROSPATENT_FIELDS = ["registration number", "registration date", "expiration date", "right holder name",
                    "foreign right holder name", "right holder country code", "right holder ogrn",
                    "right holder inn", "actual", "publication URL"]

ROSPATENT_ROWS = [
    {"registration number": "999001", "registration date": "20200115", "expiration date": "20300115",
     "right holder name": "Общество с ограниченной ответственностью «Мултон Партнерс»",
     "right holder country code": "RU", "right holder ogrn": "1000000000001", "right holder inn": "7701215046",
     "actual": "true", "publication URL": "http://www1.fips.ru/fips_servl/fips_servlet?DB=RUTM&DocNumber=999001"},
    {"registration number": "999002", "registration date": "20210301", "expiration date": "20310301",
     "right holder name": "Иванов Иван Иванович", "right holder country code": "RU",
     "right holder inn": "770000000001", "actual": "true"},
    {"registration number": "999003", "registration date": "20150601", "expiration date": "20350601",
     "right holder name": "Сосьете де Продюи Нестле СА", "right holder country code": "CH", "actual": "true"},
    {"registration number": "999004", "registration date": "20190901", "expiration date": "20290901",
     "right holder name": "Жан Дюпон", "right holder country code": "FR", "actual": "true"},
    {"registration number": "999005", "registration date": "20050101", "expiration date": "20150101",
     "right holder name": "Акционерное общество «Старый»", "right holder country code": "RU",
     "right holder ogrn": "1000000000005", "right holder inn": "5000000005", "actual": "false"},
]


def rospatent_csv(rows=ROSPATENT_ROWS) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=ROSPATENT_FIELDS)
    writer.writeheader()
    for i, row in enumerate(rows):
        row = {k: row.get(k, "") for k in ROSPATENT_FIELDS}
        if i == 0:
            row["registration number"] = "﻿" + row["registration number"]  # как в реальном файле
        writer.writerow(row)
    return "﻿" + buf.getvalue()


PAGE_LISTED = ("Annual report 2025. Coca-Cola HBC AG is listed on the London Stock Exchange and has a secondary "
               "listing on the Athens Exchange.")
QUOTE_LISTED = "Coca-Cola HBC AG is listed on the London Stock Exchange"
LISTED_ANSWER = {"relation": "listed", "object_name": "", "object_type": "company", "quote": QUOTE_LISTED}


def tiny_pdf(*pages: str) -> bytes:
    """Минимальный PDF (Helvetica, латиница), по странице на строку — чтобы pypdf разбирал настоящий файл."""
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {n} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {5 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for k, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{k} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def esef_package(*lines: str) -> bytes:
    """Пакет ESEF, каким годовой отчёт лежит в хранилище регулятора (FCA NSM): zip с отчётом .xhtml (по блоку на
    строку) и файлами таксономии."""
    import zipfile

    body = "".join(f"<div>{line}</div>" for line in lines)
    report = f'<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body>{body}</body></html>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("X-2025-12-31/META-INF/catalog.xml", "<catalog/>")
        z.writestr("X-2025-12-31/reports/X-2025-12-31-T01.xhtml", report)
        z.writestr("X-2025-12-31/example.com/xbrl/2025/X-2025-12-31.xsd", "<schema/>")
    return buf.getvalue()


MAGNIT_CAT = "https://magnit.ru/catalog/63797-testmmsoki_i_morsy?shopCode=992301&shopType=dostavka"
_HTML = "text/html; charset=utf-8"


def magnit_catalog(settings, *extra_categories):
    """Магазин и разделы для magnit_routes. Остальные пары дали бы только фиктивные 404."""
    categories = {path: cid for path, cid in settings.magnit_categories.items() if cid in ("juice", *extra_categories)}
    return dataclasses.replace(settings, magnit_shops=("992301",), magnit_categories=categories)


def magnit_category_html(paths: list[str], shop: str = "992301") -> str:
    links = "".join(f'<a href="{p}" class="unit">x</a><a href="{p}">ещё раз</a>' for p in paths)
    return f"<html><body>{links}{magnit_nuxt_data(shop)}</body></html>"


def magnit_nuxt_data(shop: str) -> str:
    """Данные приложения на странице категории, как у magnit.ru (проба 2026-10-12): плоский массив, словари
    ссылаются на элементы по номеру, значение магазина завёрнуто в ["Ref", номер]."""
    payload = [["ShallowReactive", 1], {"data": 2}, {"goodsSource": 3, "goodsShopCode": 4, "goodsShopType": 5},
               ["ShallowRef", 6], ["Ref", 7], ["Ref", 8], [], shop, "dostavka"]
    return ('<script nonce="x" type="application/json" data-nuxt-data="nuxt-app" data-ssr="true" id="__NUXT_DATA__">'
            + json.dumps(payload) + "</script>")


def magnit_product_html(*, path: str, sku: str, name: str, brand, manufacturer=None,
                        brand_as_object: bool = False) -> str:
    product = {"@context": "https://schema.org/", "@type": "Product", "@id": "https://magnit.ru" + path,
               "name": name, "url": "https://magnit.ru" + path, "sku": sku,
               "offers": {"@type": "Offer", "price": 79.99, "priceCurrency": "RUB"}}
    if brand is not None:
        product["brand"] = {"@type": "Brand", "name": brand} if brand_as_object else brand
    if manufacturer is not None:
        product["manufacturer"] = manufacturer
    crumbs = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": []}
    return ('<html><head><script type="application/ld+json">' + json.dumps(product, ensure_ascii=False)
            + '</script><script type="application/ld+json">' + json.dumps(crumbs) + "</script></head></html>")


def magnit_routes(products: dict | None = None) -> dict:
    products = products or {
        "/product/1-moy": dict(sku="1", name="Нектар Мой", brand="Мой", manufacturer="ООО «Сады Придонья»"),
        "/product/2-voda": dict(sku="2", name="Вода", brand="Вода газированная", manufacturer="Завод"),
    }
    routes = {MAGNIT_CAT: (200, magnit_category_html(list(products)).encode(), _HTML)}
    for path, p in products.items():
        routes["https://magnit.ru" + path] = (200, magnit_product_html(path=path, **p).encode(), _HTML)
    return routes


LEI_BV = "SYNTHLEI00000000BV01"
LEI_AG = "SYNTHLEI00000000AG01"


def gleif_record(lei: str, name: str, country: str, registered_as: str | None = None) -> dict:
    return {"type": "lei-records", "id": lei,
            "attributes": {"lei": lei, "entity": {"legalName": {"name": name, "language": "en"},
                                                  "legalAddress": {"country": country},
                                                  "registeredAs": registered_as}}}


def record(lei, name, country, reg_no, *, other=(), lei_status="ISSUED") -> LeiRecord:
    """Запись GLEIF действующего юрлица (ACTIVE); LEI выдан, если не сказано иначе."""
    return LeiRecord(lei, name, country, reg_no, names=(name, *other), entity_status="ACTIVE", lei_status=lei_status)


GLEIF_BV = {"data": [gleif_record(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")]}
GLEIF_AG_PARENT = {"data": gleif_record(LEI_AG, "Coca-Cola HBC AG", "CH", "CHE-000.000.001")}
GLEIF_EXCEPTION = {"data": {"type": "reporting-exceptions",
                            "attributes": {"lei": LEI_AG, "category": "DIRECT_ACCOUNTING_CONSOLIDATION_PARENT",
                                           "reason": "NON_CONSOLIDATING"}}}


# Не tests/data: правило data/ в .gitignore срабатывает на любом уровне.
EGRUL_DIR = Path(__file__).parent / "fixtures" / "egrul"


def egrul_fixture(name: str) -> str:
    """Текст настоящей выписки egrul.nalog.ru от 09.10.2026 (tests/fixtures/egrul/README.md)."""
    return (EGRUL_DIR / f"egrul-{name}.txt").read_text(encoding="utf-8")


def egrul_text(inn: str, full: str, short: str, *, participants=(), register_holder: bool = False,
               liquidated: bool = False, restricted: bool = False,
               okved: str = "11.07 Производство безалкогольных напитков") -> str:
    """Синтетическая выписка в вёрстке pypdf, как в tests/fixtures/egrul: шапка, показатели по порядку, заголовки разделов,
    порядковые номера участников и колонтитул страницы внутри блока участника.

    participants: ("ru", ИНН, ОГРН, наименование, доля) · ("foreign", наименование, страна, рег. номер, доля) ·
    ("person", ФИО, ИНН, доля) · ("fund", название ПИФ, доля) · ("state", «Российская Федерация»).
    """
    lines = ["ВЫПИСКА", "из Единого государственного реестра юридических лиц", "09.10.2026 № ЮЭ9965-26-", "200000001",
             "дата формирования выписки ", "Настоящая выписка содержит сведения о юридическом лице", full,
             "полное наименование юридического лица", "ОГРН " + " ".join(f"1{inn}00") + " ",
             "ИНН " + " ".join(inn) + " ", "№ п/п Наименование показателя Значение показателя", "1 2 3",
             "Наименование"]
    number = 0

    def field(text: str, *values: str) -> None:
        nonlocal number
        number += 1
        lines.append(f"{number} {text}")
        lines.extend(values)

    def grn() -> None:
        field("ГРН и дата внесения в ЕГРЮЛ сведений о", "данном лице", "2247802721549", "05.12.2024")

    field(f"Полное наименование на русском языке {full}")
    field(f"Сокращенное наименование на русском языке {short}")
    if liquidated:
        lines.append("Сведения о прекращении юридического лица")
        field("Способ прекращения Исключение из ЕГРЮЛ недействующего", "юридического лица")
        field("Дата прекращения 16.10.2017")
    if participants or restricted:
        lines.append("Сведения об участниках / учредителях юридического лица")
        if restricted:
            lines.append("Доступ к сведениям ограничен")
    for i, p in enumerate(participants, 1):
        if len(participants) > 1:
            lines.append(str(i))
        if p[0] == "state":
            field(f"Участник / учредитель {p[1]}")
            grn()
            field("Номинальная стоимость доли (в рублях) 1000")
            continue
        grn()
        if p[0] == "ru":
            _, org_inn, ogrn, name, share = p
            field(f"ОГРН {ogrn}")
            field(f"ИНН {org_inn}")
            field(f"Полное наименование {name}")
        elif p[0] == "foreign":
            _, name, country, reg_no, share = p
            field(f"Полное наименование {name}")
            field(f"Страна происхождения {country}")
            field(f"Регистрационный номер {reg_no}")
        elif p[0] == "person":
            _, fio, person_inn, share = p
            field("Фамилия", "Имя", "Отчество", *fio.upper().split())
            field(f"ИНН {person_inn}")
        else:  # fund
            _, name, share = p
            field(f"Название паевого инвестиционного фонда {name}")
        lines += ["Страница 2 из ", "Выписка из ЕГРЮЛ", f"09.10.2026 15:20 ОГРН 1{inn}00", "12"]
        field("Номинальная стоимость доли (в рублях) 10000")
        if share is not None:
            field(f"Размер доли (в процентах) {share:g}")
    if register_holder:
        lines.append("Сведения о держателе реестра акционеров акционерного общества")
        field("ОГРН 1045605469744")
        field("ИНН 5610083568")
        field("Полное наименование АКЦИОНЕРНОЕ ОБЩЕСТВО ВТБ РЕГИСТРАТОР")
    lines.append("Сведения об учете в налоговом органе")
    field(f"ИНН юридического лица {inn}")
    lines += ["Сведения о видах экономической деятельности по Общероссийскому классификатору",
              "видов экономической деятельности", "Сведения об основном виде деятельности",
              "ОКВЭД ОК 029-2014 (КДЕС Ред. 2)"]
    field(f"Код и наименование вида деятельности {okved}")
    lines.append("Сведения о дополнительных видах деятельности")
    return "\n".join(lines) + "\n"


def egrul_rows(inn: str, rows: list[str]) -> str:
    """Выписка из готовых показателей: «hdr:…» — заголовок раздела, остальное нумеруется по порядку."""
    lines = ["ВЫПИСКА", "ОГРН " + " ".join(f"1{inn}00") + " ", "ИНН " + " ".join(inn) + " ", "1 2 3"]
    n = 0
    for row in rows:
        if row.startswith("hdr:"):
            lines.append(row[4:])
        else:
            n += 1
            lines.append(f"{n} {row}")
    return "\n".join(lines) + "\n"


# АО «Иркутскэнерго» (ИНН 3800000220): единственный акционер — АО «Эн+ Генерация», доли в процентах нет (боевая
# выписка, 10.10.2026). Варианты акционера — иностранное юрлицо и физлицо (синтетика).
SOLE_RU = ["ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 2243800162274 23.04.2024", "ОГРН 5087746073817",
           "ИНН 7706697347", 'Полное наименование АКЦИОНЕРНОЕ ОБЩЕСТВО "ЭН+ ГЕНЕРАЦИЯ"',
           "ГРН и дата внесения в ЕГРЮЛ записи, содержащей указанные сведения 2243800543413 06.12.2024",
           "Номинальная стоимость доли (в рублях) 4766807700",
           "ГРН и дата внесения в ЕГРЮЛ записи, содержащей указанные сведения 2243800162274 23.04.2024"]
SOLE_FOREIGN = ["ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 2243800162274 23.04.2024",
                "Полное наименование EN+ HOLDING LIMITED", "Страна происхождения КИПР",
                "Регистрационный номер НЕ 333642", "Номинальная стоимость доли (в рублях) 4766807700"]
SOLE_PERSON = ["ГРН и дата внесения в ЕГРЮЛ сведений о данном лице 2243800162274 23.04.2024",
               "Фамилия Имя Отчество ПЕТРОВ ПЁТР ПЕТРОВИЧ", "ИНН 500000000001",
               "Номинальная стоимость доли (в рублях) 4766807700"]


def egrul_sole_shareholder(sole: list[str], inn: str = "3800000220") -> str:
    return egrul_rows(inn, [
        "Полное наименование на русском языке ИРКУТСКОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО ЭНЕРГЕТИКИ И ЭЛЕКТРИФИКАЦИИ",
        'Сокращенное наименование на русском языке АО "ИРКУТСКЭНЕРГО"',
        "hdr:Сведения о наличии у юридического лица", "hdr:наименования на английском языке",
        "Полное наименование на английском языке IRKUTSK JOINT STOCK COMPANY OF ENERGETICS AND ELECTRIFICATION",
        "ГРН и дата внесения в ЕГРЮЛ записи, содержащей указанные сведения 2213800000001 01.02.2021",
        "Сокращенное наименование на английском языке IRKUTSKENERGO JSC",
        "hdr:Сведения о единственном акционере", *sole,
        "hdr:Сведения о держателе реестра акционеров акционерного общества", "ОГРН 1045605469744",
        "ИНН 5610083568", "Полное наименование АКЦИОНЕРНОЕ ОБЩЕСТВО ВТБ РЕГИСТРАТОР",
        "hdr:Сведения об учете в налоговом органе", f"ИНН юридического лица {inn}"])


def egrul_owned_by(inn: str, owner_inn: str, share: float = 100) -> str:
    return egrul_text(inn, f'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "Ю{inn[-3:]}"', f'ООО "Ю{inn[-3:]}"',
                      participants=[("ru", owner_inn, f"1{owner_inn}00", f'ООО "Ю{owner_inn[-3:]}"', share)])


# Строки поиска egrul.nalog.ru (/search-result): g — руководитель (физлицо), t — токен выписки.
EGRUL_SEARCH_MULTON = [
    {"c": "ООО \"МУЛТОН ПАРТНЕРС\"", "g": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР: Иванов Иван Иванович", "i": "7701215046", "k": "ul",
     "n": "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ \"МУЛТОН ПАРТНЕРС\"", "o": "1025202617461", "rn": "Г.Москва",
     "r": "23.12.2002", "t": "TOKEN-MULTON", "cnt": "2", "pg": "1", "tot": "2"},
    {"c": "ООО \"МУЛТОН\"", "g": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР: Петров Пётр Петрович", "i": "7724942489", "k": "ul",
     "n": "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ \"МУЛТОН\"", "o": "5147746293063", "rn": "Г.Москва",
     "e": "16.10.2017", "t": "TOKEN-DEAD"},
]
# Точный поиск ЕГРЮЛ «афк система» (2026-10-15): без ОПФ совпадают ПАО и действующее ООО — строки без ФИО руководителя.
PAO_SISTEMA = {"c": 'ПАО АФК "СИСТЕМА"', "n": 'ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "АКЦИОНЕРНАЯ ФИНАНСОВАЯ КОРПОРАЦИЯ '
               '"СИСТЕМА"', "i": "7703104630", "k": "ul", "rn": "Г.Москва"}
OOO_SISTEMA = {"c": 'ООО "АФК "СИСТЕМА"', "n": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "АФК "СИСТЕМА"',
               "i": "2627027132", "k": "ul", "rn": "Ставропольский край"}
EGRUL_SEARCH_SADY = [
    {"c": "АО \"САДЫ ПРИДОНЬЯ\"", "i": "3400000011", "k": "ul", "n": "АКЦИОНЕРНОЕ ОБЩЕСТВО \"САДЫ ПРИДОНЬЯ\"",
     "o": "1000000000011", "rn": "ВОЛГОГРАДСКАЯ ОБЛАСТЬ", "t": "T11", "cnt": "3", "pg": "1", "tot": "3"},
    {"c": "ООО \"ТД САДЫ ПРИДОНЬЯ\"", "i": "3400000012", "k": "ul",
     "n": "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ \"ТОРГОВЫЙ ДОМ САДЫ ПРИДОНЬЯ\"", "o": "1000000000012",
     "rn": "ВОЛГОГРАДСКАЯ ОБЛАСТЬ", "t": "T12"},
    {"c": "ИП ИВАНОВ И.И.", "i": "500000000001", "k": "fl", "n": "Иванов Иван Иванович", "t": "T13"},
]


def shelf_pair(con, brand_name: str, raw: str, category: str = "juice") -> str:
    """Бренд и строка полки с производителем raw (источник — карточка товара); название — в очереди manufacturer_name
    (pending; одно название бывает у нескольких брендов). Возвращает id бренда."""
    brand_id = store.upsert_brand(con, brand_name, category)
    sku = f"{brand_id}-{match_key(raw)}"
    url = f"https://magnit.ru/product/{sku}"
    sid = store.add_source(con, url=url, kind="retailer", publisher="magnit.ru", content=url.encode())
    con.execute("INSERT INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, category_id, "
                "url, source_id, brand_id, observed_at) VALUES ('magnit', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sku, f"{brand_name} товар", brand_name, raw, org_query(raw), category, url, sid, brand_id, clock.now_iso()))
    con.execute("INSERT OR IGNORE INTO manufacturer_name(name_norm, raw_name) VALUES (?, ?)", (org_query(raw), raw))
    return brand_id


def legacy(con, brand_name: str, raw: str, org_id: str, *, claim: bool = True, category: str = "juice") -> str:
    """Пара, сопоставленная до сверки с реестром: название разрешено в org_id (юрлицо заводится) и, если claim, —
    утверждение с карточки, как ставил прежний manufacturers.link_brands."""
    brand_id = shelf_pair(con, brand_name, raw, category)
    if org_id.startswith("ru:"):
        upsert_ru_org(con, org_id[3:])
    else:
        store.upsert_org(con, store.Org(id=org_id, name=raw, kind="foreign", country=org_id.split(":")[1]))
    con.execute("UPDATE manufacturer_name SET org_id = ?, status = 'resolved', method = 'parser', confidence = 1.0, "
                "resolved_at = ? WHERE name_norm = ?", (org_id, clock.now_iso(), org_query(raw)))
    if claim:
        sid = con.execute("SELECT source_id FROM shelf_item WHERE brand_id = ? AND manufacturer_norm = ?",
                          (brand_id, org_query(raw))).fetchone()[0]
        store.add_claim(con, subject=store.ref("brand", brand_id), relation="manufacturer", obj=store.ref("org", org_id),
                        source_id=sid, method="parser", confidence=1.0)
    return brand_id


def upsert_ru_org(con, inn: str) -> str:
    return store.upsert_org(con, store.Org(id=store.ru_org_id(inn), name=f"ООО «Тест {inn}»", kind="ru", country="RU",
                                           inn=inn))


def declare_pair(con, brand_id: str, raw: str, inn: str | None = None, *, outcome: str = "new",
                 org_id: str | None = None, foreign_name: str | None = None) -> None:
    """Исход сверки пары с реестром деклараций (строка maker_check) с источником fsa.gov.ru; российское юрлицо org_id
    заводится, если его ещё нет."""
    sid = store.add_source(con, url=fsa.PASSPORT_URL, kind="registry", publisher=fsa.PUBLISHER,
                           content=b"data-20260831-structure-20260907.7z", published_at="2026-08-31")
    if org_id and not con.execute("SELECT 1 FROM org WHERE id = ?", (org_id,)).fetchone():
        upsert_ru_org(con, org_id[3:])
    con.execute("INSERT OR REPLACE INTO maker_check(brand_id, name_norm, outcome, inn, foreign_name, decl_no, source_id, "
                "org_id, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (brand_id, org_query(raw), outcome, inn, foreign_name, "ЕАЭС N RU Д-TEST", sid, org_id, clock.now_iso()))
