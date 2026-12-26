"""Очередь ручного пополнения owner-pages (owner-pages-queue) и сухая проба новой записи (owner-page-try)."""
import datetime as dt
import tomllib
from dataclasses import replace

import httpx

from brands import cli, clock, db, owner_queue, resolve, store
from brands.http import Http
from brands.llm import ExtractedClaim, LlmError
from brands.owner_pages import parse
from brands.persons import find_leaks
from brands.steps import gaps
from fakes import FakeLlm, mock_http
from samples import LISTED_ANSWER, PAGE_LISTED

AG = "xx:CH:1"
AO = "ru:5000000004"
LONE = "nm:CY:lone"
HTML = "text/html; charset=utf-8"


def add(con, subject, relation, obj, kind, publisher, tag, **kw):
    sid = store.add_source(con, url=f"https://{publisher}/{tag}", kind=kind, publisher=publisher,
                           content=f"{publisher}{tag}".encode())
    store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=sid, method="parser", **kw)
    return sid


def shelf(con, brand_id, maker_org, n, *, days_ago=0):
    """n товаров бренда на полке «Магнита», производитель на этикетке — maker_org."""
    norm = f"maker-{maker_org}"
    con.execute("INSERT OR IGNORE INTO manufacturer_name(name_norm, raw_name, org_id, status) "
                "VALUES (?, ?, ?, 'resolved')", (norm, norm, maker_org))
    sid = store.add_source(con, url=f"https://magnit.ru/{brand_id}/{days_ago}", kind="retailer",
                           publisher="magnit.ru", content=f"{brand_id}{days_ago}".encode())
    at = (clock.now() - dt.timedelta(days=days_ago)).isoformat()
    for i in range(n):
        con.execute("INSERT INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, "
                    "category_id, url, source_id, brand_id, observed_at) VALUES ('magnit', ?, 'Товар', ?, ?, ?, "
                    "'juice', ?, ?, ?, ?)", (f"{brand_id}-{days_ago}-{i}", brand_id, norm, norm,
                                             f"https://magnit.ru/product/{brand_id}-{i}", sid, brand_id, at))
    store.add_claim(con, subject=f"brand:{brand_id}", relation="manufacturer", obj=f"org:{maker_org}", source_id=sid,
                    method="parser")


def owner_pages_file(settings, *records):
    settings.owner_pages_path.write_text("".join(
        f'[[page]]\norg = "{org}"\nurl = "{url}"\nkind = "company_report"\n' + (f'text_from = "{tf}"\n' if tf else "")
        for org, url, tf in records), encoding="utf-8")


def fixture_db(con, settings):
    """Coca-Cola HBC AG (дальше данных нет) — у двух брендов по одному свежему товару; АО «Закрытое» (акционеры не
    раскрываются) — у одного бренда три свежих товара и один давний; Lone Holding — без брендов."""
    for org in (store.Org(id=AG, name="Coca-Cola HBC AG", name_en="Coca-Cola HBC AG", kind="foreign", country="CH"),
                store.Org(id="ru:7701215046", name="ООО «Мултон Партнерс»", kind="ru", inn="7701215046"),
                store.Org(id=AO, name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"),
                store.Org(id=LONE, name="Lone Holding Ltd", kind="foreign", country="CY")):
        store.upsert_org(con, org)
    add(con, "org:ru:7701215046", "owner", f"org:{AG}", "registry", "egrul", "m", share_exact=100.0)
    add(con, f"org:{AG}", "chain_end", "end:foreign_untraced", "registry", "gleif", "ag")
    add(con, f"org:{AO}", "chain_end", "end:ao_not_disclosed", "registry", "egrul", "ao")
    add(con, f"org:{LONE}", "chain_end", "end:not_researched", "registry", "gleif", "lone")
    for name, maker, n in (("Добрый", "ru:7701215046", 1), ("Рич", "ru:7701215046", 1), ("Свой", AO, 3)):
        shelf(con, store.upsert_brand(con, name, "juice"), maker, n)
    shelf(con, store.upsert_brand(con, "Свой", "juice"), AO, 1, days_ago=100)  # пропал с полки — не считается
    assert resolve.run(con, settings).status == "ok"
    owner_pages_file(settings, (AG, "https://www.coca-colahellenic.com/a", None),
                     (AG, "https://www.coca-colahellenic.com/report.zip", "Swiss statutory reporting"),
                     (AO, "https://www.zakrytoe.example/o-kompanii/", None))
    gaps.note_page(con, AG, "https://www.coca-colahellenic.com/a", "error", "https://www.coca-colahellenic.com/a: "
                   "HTTP 404")
    gaps.note_page(con, AG, "https://www.coca-colahellenic.com/report.zip", "text_from",
                   "https://www.coca-colahellenic.com/report.zip: в тексте нет строки text_from", truncated=True)
    gaps.note_page(con, AG, "https://old.example/removed", "error", "старая запись, из файла удалена")
    con.execute("UPDATE org SET gaps_checked_at = '2026-10-01T06:00:00+00:00' WHERE id = ?", (AG,))


def subsidiary(con, settings):
    store.upsert_org(con, store.Org(AO, "Завод", "ru", inn=AO[3:]))
    store.upsert_org(con, store.Org("ru:5000000001", "Группа", "ru", inn="5000000001"))
    store.upsert_org(con, store.Org(AG, "Holding AG", "foreign", country="CH"))
    shelf(con, store.upsert_brand(con, "Тест", "juice"), AO, 2)
    add(con, f"org:{AO}", "owner", "org:ru:5000000001", "company_report", "group.example", "list", share_exact=40)
    settings.owner_pages_path.write_text(
        f'[[page]]\norg = "{AO}"\nurl = "https://group.example/list"\nkind = "company_report"\n'
        'subsidiary_of = { name = "Группа", country = "RU" }\n', encoding="utf-8")


def test_review_priorities_reconstructs_only_missing_consolidation(con, settings):
    subsidiary(con, settings)
    add(con, f"org:{AO}", "owner", f"org:{AG}", "company_report", "holding.example", "report", share_exact=60)
    assert resolve.run(con, settings).stats["control_conflicts"] == 1
    con.execute("UPDATE build SET stats = '{}'")
    assert owner_queue.review_priorities(con, settings).count("Свежих товаров: 2") == 2
    con.execute("""UPDATE build SET stats = '{"consolidated":[]}'""")
    assert "Свежих товаров" not in owner_queue.review_priorities(con, settings)


def test_held_review_follows_consolidated_parent_in_legacy_builds(con, settings):
    subsidiary(con, settings)
    assert resolve.run(con, settings).status == "ok"
    add(con, "org:ru:5000000001", "owner", f"org:{AG}", "registry", "egrul", "parent", share_exact=100)
    held = resolve.run(con, replace(settings, breaker_min_brands=1))
    assert held.status == "held"
    con.execute("UPDATE build SET stats = '{}'")
    report = owner_queue.review_build(con, settings, held.build_id)
    assert "  добавлено: Группа: владелец — Holding AG" in report


def test_queue_is_sorted_by_fresh_items_then_brands(con, settings):
    fixture_db(con, settings)
    rows = owner_queue.queue(con, settings)
    assert [(r.org_id, r.items, r.brands) for r in rows] == [
        (AO, 3, ["Свой"]), (AG, 2, ["Добрый", "Рич"]), (LONE, 0, [])]
    assert rows[1].ends == ["foreign_untraced"] and rows[1].checked_at == "2026-10-01T06:00:00+00:00"
    assert [p.url for p, _ in rows[1].pages] == ["https://www.coca-colahellenic.com/a",
                                                 "https://www.coca-colahellenic.com/report.zip"]
    assert rows[0].pages[0][1] is None and rows[2].pages == []  # не читалась; записей в файле нет


def test_report_lists_read_errors_and_text_from_separately(con, settings):
    fixture_db(con, settings)
    text = owner_queue.render(con, settings, owner_queue.queue(con, settings))
    table, errors = text.split("## Ошибки чтения")
    errors, text_from = errors.split("## Обновить text_from")
    assert table.index("АО «Закрытое» `ru:5000000004`") < table.index("Coca-Cola HBC AG") < table.index("Lone Holding")
    assert "Иностранная компания; дальше данных нет" in table and "2: Добрый, Рич" in table
    assert "не читалась" in table and "old.example" not in text  # строка итога без записи в файле — не в отчёте
    assert "https://www.coca-colahellenic.com/a" in errors and "HTTP 404" in errors and "report.zip" not in errors
    assert "report.zip" in text_from and "урезан" in table
    limited = owner_queue.render(con, settings, owner_queue.queue(con, settings), limit=1)
    assert "Lone Holding" not in limited.split("## Ошибки чтения")[0]


def test_queue_command_writes_markdown_and_changes_nothing(con, settings, tmp_path, capsys):
    fixture_db(con, settings)
    before = db.dump_text(con)
    out = tmp_path / "queue.md"
    assert cli.main(["owner-pages-queue", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == capsys.readouterr().out
    assert db.dump_text(con) == before


TRY_URL = "https://news-one.example/a"


def try_record(**extra):
    return {"org": AG, "url": TRY_URL, "kind": "press", **extra}


def ag_only(con):
    store.upsert_org(con, store.Org(id=AG, name="Coca-Cola HBC AG", name_en="Coca-Cola HBC AG", kind="foreign",
                                    country="CH"))


def test_try_reads_the_page_without_writing_anything(con, settings, tmp_path):
    ag_only(con)
    text = PAGE_LISTED + " Kar-Tess Holding owns 23.3% of Coca-Cola HBC AG. Chairman Ivan Ivanov owns 2% of " \
                         "Coca-Cola HBC AG."
    answers = [LISTED_ANSWER,
               {"relation": "owner", "object_name": "Kar-Tess Holding", "object_type": "company",
                "object_country": "CY", "share": 23.3, "quote": "Kar-Tess Holding owns 23.3% of Coca-Cola HBC AG"},
               {"relation": "owner", "object_name": "Ivan Ivanov", "object_type": "person", "share": 2,
                "quote": "Chairman Ivan Ivanov owns 2% of Coca-Cola HBC AG"}]
    http = mock_http(tmp_path, {TRY_URL: (200, f"<html><body><p>{text}</p></body></html>".encode(), HTML)})
    before = db.dump_text(con)
    code, lines = owner_queue.try_page(con, http, FakeLlm(claims=answers), try_record())
    out = "\n".join(lines)
    assert code == 0 and db.dump_text(con) == before
    assert not (settings.cache_dir / "http").exists()
    assert "принято 2, отвергнуто 1" in out and "Kar-Tess Holding" in out and "23.3" in out
    assert "Ivan Ivanov" not in out and "London Stock Exchange" not in out  # ни физлиц, ни цитат
    toml = out.split("config/owner-pages.toml:\n", 1)[1]
    assert parse(tomllib.loads(toml)) == parse({"page": [try_record()]})


def test_person_owner_is_shown_without_a_name():
    claim = ExtractedClaim("owner", "Ivan Ivanov", "person", None, 30.0, None, "Ivan Ivanov owns 30%")
    assert owner_queue.describe(claim) == "владелец — физлица, доля 30%"


def test_try_refuses_bad_record_and_robots_disallow(con, tmp_path):
    ag_only(con)
    llm = FakeLlm(claims=[LISTED_ANSWER])
    http = mock_http(tmp_path, {TRY_URL: (200, f"<p>{PAGE_LISTED}</p>".encode(), HTML)})
    code, lines = owner_queue.try_page(con, http, llm, try_record(kind="blog"))
    assert code == 1 and "kind" in lines[0]
    code, lines = owner_queue.try_page(con, http, llm, try_record(org="ru:7701215046"))
    assert code == 1 and "нет в базе" in lines[0]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, content=PAGE_LISTED.encode(), headers={"content-type": HTML})

    closed = Http(tmp_path / "c2", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    code, lines = owner_queue.try_page(con, closed, llm, try_record())
    assert code == 1 and "robots.txt" in lines[-1] and llm.calls == []


def test_try_names_missing_text_from_and_llm_error_type(con, tmp_path):
    ag_only(con)
    http = mock_http(tmp_path, {TRY_URL: (200, f"<p>{PAGE_LISTED}</p>".encode(), HTML)})
    code, lines = owner_queue.try_page(con, http, FakeLlm(claims=[]), try_record(text_from="Swiss statutory"))
    assert code == 1 and "text_from" in lines[-1]

    def down(user):
        raise LlmError("ответ модели: Ivan Ivanov")

    code, lines = owner_queue.try_page(con, http, FakeLlm(claims=down), try_record())
    assert code == 1 and lines[-1] == "LLM: LlmError"


def test_try_command_builds_the_record_from_options(con, settings, tmp_path, monkeypatch, capsys):
    ag_only(con)
    http = mock_http(tmp_path, {TRY_URL: (200, f"<p>{PAGE_LISTED}</p>".encode(), HTML)})
    monkeypatch.setattr(cli.Ctx, "http", property(lambda self: http))
    monkeypatch.setattr(cli.Ctx, "llm", property(lambda self: FakeLlm(claims=[LISTED_ANSWER])))
    assert cli.main(["owner-page-try", AG, TRY_URL, "--kind", "company_report", "--subsidiary-name",
                     "Coca-Cola HBC AG", "--subsidiary-country", "CH", "--note", "отчёт группы"]) == 0
    toml = capsys.readouterr().out.split("config/owner-pages.toml:\n", 1)[1]
    (page,) = parse(tomllib.loads(toml))
    assert page.subsidiary_of == ("Coca-Cola HBC AG", "CH") and page.note == "отчёт группы"
    assert cli.main(["owner-page-try", AG, TRY_URL, "--kind", "press", "--own-site"]) == 1
    assert "own_site" in capsys.readouterr().err
    assert find_leaks(db.dump_text(con), ["Ivan Ivanov"]) == []


def test_rank_impact_and_expired_reports(con, settings):
    fixture_db(con, settings)
    path = settings.owner_pages_path
    path.write_text(path.read_text(encoding="utf-8") + "report_year = 2023\n", encoding="utf-8")
    rows = owner_queue.queue(con, settings)
    assert [r.rank_impact for r in rows] == [1, 1, 0]
    assert "2023" in owner_queue.render(con, settings, rows, limit=1)
