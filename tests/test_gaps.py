"""Шаг gaps: владельцы концов цепочек со страниц из config/owner-pages.toml — прямое чтение, без поисковиков."""
import datetime as dt

import httpx
import pytest

from brands import clock, db, store
from brands.http import Http
from brands.llm import LlmError
from brands.owner_pages import OwnerPage
from brands.persons import find_leaks
from brands.sources.egrul import EgrulError
from brands.steps import gaps, manufacturers
from fakes import FakeEgrul, FakeLlm, mock_http
from samples import LISTED_ANSWER, PAGE_LISTED, QUOTE_LISTED, esef_package, tiny_pdf

AG = "xx:CH:CHE-000.000.001"
HTML = "text/html; charset=utf-8"
CHALLENGE = (b"<html><head><title>Just a moment...</title></head><body>"
             b'<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script></body></html>')
CLOSED_QUOTE = "Единственным акционером АО «Закрытое» является ООО «Родитель»"
CLOSED_ANSWER = {"relation": "owner", "object_name": "ООО «Родитель»", "object_type": "company",
                 "object_country": "RU", "quote": CLOSED_QUOTE}


def html(text: str) -> bytes:
    return f"<html><body><p>{text}</p></body></html>".encode("utf-8")


def page(url: str, *, org: str = AG, kind: str = "press", pdf_pages: str | None = None,
         own_site: bool = False, text_from: str | None = None,
         subsidiary_of: tuple[str, str] | None = None) -> OwnerPage:
    return OwnerPage(org, url, kind, pdf_pages, "", own_site, text_from, subsidiary_of)


def untraced_ag(con):
    store.upsert_org(con, store.Org(id=AG, name="Coca-Cola HBC AG", name_en="Coca-Cola HBC AG", kind="foreign",
                                    country="CH"))
    sid = store.add_source(con, url="https://api.gleif.org/x", kind="registry", publisher="gleif", content=b"{}")
    store.add_claim(con, subject=f"org:{AG}", relation="chain_end", obj="end:foreign_untraced", source_id=sid,
                    method="parser")


def closed_ao(con):
    store.upsert_org(con, store.Org(id="ru:5000000004", name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"))
    sid = store.add_source(con, url="https://egrul.nalog.ru/#inn=5000000004", kind="registry", publisher="egrul",
                           content=b"x")
    store.add_claim(con, subject="org:ru:5000000004", relation="chain_end", obj="end:ao_not_disclosed",
                    source_id=sid, method="parser")
    return page("https://www.kommersant.ru/doc/1", org="ru:5000000004")


def llm_rows(con):
    return con.execute("SELECT c.object, c.quote, c.share_exact, s.kind, s.publisher FROM claim c "
                       "JOIN source s ON s.id = c.source_id WHERE c.method = 'llm'").fetchall()


def test_listing_from_two_press_pages(con, settings, tmp_path):
    untraced_ag(con)
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML),
                                "https://www.news-two.example/b": (200, html(PAGE_LISTED), HTML)})
    pages = [page("https://news-one.example/a"), page("https://www.news-two.example/b")]
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, pages)
    assert counts["claims"] == 2 and counts["pages"] == 2 and counts["rejected"] == 0 and counts["no_pages"] == 0
    rows = llm_rows(con)
    assert {r["publisher"] for r in rows} == {"news-one.example", "news-two.example"}
    assert all(r["object"] == "end:public_company" and r["quote"].startswith("sha256:") and r["kind"] == "press"
               for r in rows)
    assert con.execute("SELECT gaps_checked_at FROM org").fetchone()[0] == "2026-10-08T12:00:00+00:00"


def test_changing_kind_and_rereading_keeps_one_source_per_kind(con):
    untraced_ag(con)
    org = con.execute("SELECT * FROM org WHERE id = ?", (AG,)).fetchone()
    url = "https://news-one.example/a"
    for kind in ("press", "company_report", "company_report", "press"):
        gaps.save(con, org, page(url, kind=kind), PAGE_LISTED, [], None)
    assert [r[0] for r in con.execute("SELECT kind FROM source WHERE url = ? ORDER BY id", (url,))] == [
        "press", "company_report"]


def test_kind_comes_from_the_file_and_only_given_pdf_pages_are_read(con, settings, tmp_path):
    untraced_ag(con)
    url = "https://www.coca-colahellenic.com/report.pdf"
    http = mock_http(tmp_path, {url: (200, tiny_pdf("Cover page", PAGE_LISTED, "Appendix"), "application/pdf")})
    llm = FakeLlm(claims=[LISTED_ANSWER])
    assert gaps.run(con, http, llm, settings, [page(url, kind="company_report", pdf_pages="2")])["claims"] == 1
    assert llm_rows(con)[0]["kind"] == "company_report"
    assert QUOTE_LISTED in llm.calls[0][1] and "Cover page" not in llm.calls[0][1]


BV = "xx:NL:58229906"
REPORT_URL = "https://data.fca.org.uk/artefacts/NSM/DirectUpload/NI-000141275/report.zip"
BV_ROW = "Coca-Cola HBC Holdings B.V., Amsterdam 100% 100%"
BV_ANSWER = {"relation": "owner", "object_name": "Coca-Cola HBC AG", "object_type": "company",
             "object_country": "CH", "share": 100, "quote": BV_ROW}


def untraced_bv(con):
    store.upsert_org(con, store.Org(id=BV, name='"КОКА-КОЛА ЭЙЧБИСИ ХОЛДИНГС БИ.ВИ."',
                                    name_en="Coca-Cola HBC Holdings B.V.", kind="foreign", country="NL"))
    sid = store.add_source(con, url="https://api.gleif.org/bv", kind="registry", publisher="gleif", content=b"{}")
    store.add_claim(con, subject=f"org:{BV}", relation="chain_end", obj="end:foreign_untraced", source_id=sid,
                    method="parser")


def annual_report() -> bytes:
    """Годовой отчёт на сотни страниц: раздел об отчётности самой компании — далеко за llm.MAX_TEXT от начала."""
    return esef_package(*["Strategic report. Coca-Cola HBC grows."] * 800,
                        "Coca-Cola HBC AG (the ‘Company’) was incorporated on 19 September 2012.",
                        "Direct subsidiary Share of capital Share of votes", BV_ROW)


def test_long_report_from_the_regulator_is_read_from_the_given_line(con, settings, tmp_path):
    # отчёт Coca-Cola HBC AG в хранилище FCA — пакет ESEF; text_from задаёт место, как pdf_pages у PDF
    untraced_bv(con)
    http = mock_http(tmp_path, {REPORT_URL: (200, annual_report(), "application/zip")})
    llm = FakeLlm(claims=[BV_ANSWER])
    pages = [page(REPORT_URL, org=BV, kind="company_report",
                  text_from="Coca-Cola HBC AG (the 'Company') was incorporated")]
    counts = gaps.run(con, http, llm, settings, pages)
    assert counts["claims"] == 1 and counts["truncated"] == 0
    assert "Strategic report" not in llm.calls[0][1] and BV_ROW in llm.calls[0][1]
    row = con.execute("SELECT c.object, c.share_exact, s.publisher FROM claim c JOIN source s ON s.id = c.source_id "
                      "WHERE c.relation = 'owner'").fetchone()
    assert tuple(row) == ("org:nm:CH:cocacolahbcag", 100, "fca.org.uk")


def test_report_longer_than_the_llm_sees_after_text_from_is_counted_truncated(con, settings, tmp_path):
    # хвост с места text_from не режется до MAX_TEXT заранее — иначе усечение отчёта счётчику не видно
    untraced_bv(con)
    report = esef_package("Coca-Cola HBC AG (the ‘Company’) was incorporated on 19 September 2012.", BV_ROW,
                          *["Notes to the financial statements."] * 1000)
    http = mock_http(tmp_path, {REPORT_URL: (200, report, "application/zip")})
    pages = [page(REPORT_URL, org=BV, kind="company_report",
                  text_from="Coca-Cola HBC AG (the 'Company') was incorporated")]
    counts = gaps.run(con, http, FakeLlm(claims=[BV_ANSWER]), settings, pages)
    assert counts["claims"] == 1 and counts["truncated"] == 1


def test_document_without_the_text_from_line_is_an_error_and_org_is_retried(con, settings, tmp_path):
    # отчёт заменили или вёрстка сменилась: строки нет — ошибка источника, а не «утверждений нет» на 30 дней
    untraced_bv(con)
    http = mock_http(tmp_path, {REPORT_URL: (200, annual_report(), "application/zip")})
    llm = FakeLlm(claims=[BV_ANSWER])
    pages = [page(REPORT_URL, org=BV, kind="company_report", text_from="Swiss statutory reporting 2031")]
    counts = gaps.run(con, http, llm, settings, pages)
    assert counts["errors"] == 1 and counts["claims"] == 0 and llm.calls == []
    assert con.execute("SELECT gaps_checked_at FROM org").fetchone()[0] is None


MULTON_AO = "ru:7810249327"
SUBSIDIARIES = ["15. Interests in other entities",
                "The following are the principal subsidiaries of the Group as at 31 December:",
                "LLC “Multon Partners” Russia 100.0% 100.0%", "Multon AO Russia 50.0% 50.0%",
                "Nigerian Bottling Company Ltd Nigeria 100.0% 100.0%"]
MULTON_ROW = {"relation": "owner", "object_name": "Coca-Cola HBC Group", "object_type": "company",
              "object_country": "CH", "share": 50, "quote": "Multon AO Russia 50.0% 50.0%"}
CCH = ("Coca-Cola HBC AG", "CH")


def multon_ao(con):
    store.upsert_org(con, store.Org(id=MULTON_AO, name='АО  "МУЛТОН"', name_en='JSC "MULTON"', kind="ru",
                                    inn="7810249327"))
    sid = store.add_source(con, url="https://egrul.nalog.ru/#inn=7810249327", kind="registry", publisher="egrul",
                           content=b"x")
    store.add_claim(con, subject=f"org:{MULTON_AO}", relation="chain_end", obj="end:ao_not_disclosed",
                    source_id=sid, method="parser")


def test_row_of_the_group_subsidiary_list_names_the_group_as_owner(con, settings, tmp_path):
    # отчёт Coca-Cola HBC AG: «Multon AO — Russia — 50.0%» в списке дочерних компаний. Владельца строка не называет
    # (LLM пишет «Coca-Cola HBC Group») — его называет запись файла; решение владельца 2026-10-13
    multon_ao(con)
    http = mock_http(tmp_path, {REPORT_URL: (200, esef_package(*SUBSIDIARIES), "application/zip")})
    plain = page(REPORT_URL, org=MULTON_AO, kind="company_report")
    counts = gaps.run(con, http, FakeLlm(claims=[MULTON_ROW]), settings, [plain])
    assert counts["claims"] == 0 and counts["rejected"] == 1  # без subsidiary_of — как раньше: владелец не назван
    con.execute("UPDATE org SET gaps_checked_at = NULL")
    listed = page(REPORT_URL, org=MULTON_AO, kind="company_report", subsidiary_of=CCH)
    counts = gaps.run(con, http, FakeLlm(claims=[MULTON_ROW]), settings, [listed])
    assert counts["claims"] == 1 and counts["rejected"] == 0
    row = con.execute("SELECT object, share_exact FROM claim WHERE relation = 'owner'").fetchone()
    assert tuple(row) == ("org:nm:CH:cocacolahbcag", 50)
    assert con.execute("SELECT name FROM org WHERE id = 'nm:CH:cocacolahbcag'").fetchone()[0] == "Coca-Cola HBC AG"


def test_llm_is_asked_again_when_it_retells_the_row_instead_of_quoting(con, settings, tmp_path):
    # одну и ту же строку таблицы LLM то цитирует дословно, то склеивает с заголовком через многоточие (2 раза из 4 на
    # отчёте Coca-Cola HBC): пересказ проверку цитаты не проходит — без повтора юрлицо ждало бы следующей попытки 30 дней
    multon_ao(con)
    http = mock_http(tmp_path, {REPORT_URL: (200, esef_package(*SUBSIDIARIES), "application/zip")})
    retold = {**MULTON_ROW, "quote": "The following are the principal subsidiaries of the Group … Multon AO Russia 50.0%"}
    answers = [[retold], [MULTON_ROW]]
    llm = FakeLlm(claims=lambda user: answers.pop(0))
    listed = page(REPORT_URL, org=MULTON_AO, kind="company_report", subsidiary_of=CCH)
    counts = gaps.run(con, http, llm, settings, [listed])
    assert counts["claims"] == 1 and counts["rejected"] == 0 and len(llm.calls) == 2
    con.execute("UPDATE org SET gaps_checked_at = NULL")
    stubborn = FakeLlm(claims=[retold])
    counts = gaps.run(con, http, stubborn, settings, [listed])
    assert counts["rejected"] == 1 and len(stubborn.calls) == gaps.ATTEMPTS  # спрашиваем не бесконечно
    silent = FakeLlm(claims=[])
    con.execute("UPDATE org SET gaps_checked_at = NULL")
    gaps.run(con, http, silent, settings, [listed])
    assert len(silent.calls) == 1  # утверждений нет вовсе — повторять нечего


def test_group_report_keeps_the_other_rules(con, settings, tmp_path):
    multon_ao(con)
    http = mock_http(tmp_path, {REPORT_URL: (200, esef_package(*SUBSIDIARIES), "application/zip")})
    answers = [
        {**MULTON_ROW, "quote": "Multon AO Russia 100.0% 100.0%"},                    # цитаты нет в документе
        {**MULTON_ROW, "quote": "Nigerian Bottling Company Ltd Nigeria 100.0% 100.0%"},  # строка о другой компании
        {**MULTON_ROW, "object_name": "PepsiCo Inc."},                                 # LLM назвала не эту группу
        {"relation": "owner", "object_name": "", "object_type": "person", "quote": MULTON_ROW["quote"]},
    ]
    counts = gaps.run(con, http, FakeLlm(claims=answers), settings,
                      [page(REPORT_URL, org=MULTON_AO, kind="company_report", subsidiary_of=CCH)])
    assert counts["claims"] == 0 and counts["rejected"] == 4


def test_rejects_unverified_person_and_unrelated(con, settings, tmp_path):
    untraced_ag(con)
    answers = [
        {"relation": "owner", "object_name": "Kar-Tess Holding", "object_type": "company", "object_country": "CY",
         "quote": "Kar-Tess Holding owns 23% of Coca-Cola HBC AG"},   # цитаты нет на странице
        {"relation": "owner", "object_name": "", "object_type": "person", "quote": QUOTE_LISTED},
        {"relation": "owner", "object_name": "PepsiCo Inc.", "object_type": "company", "quote": QUOTE_LISTED},
    ]
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=answers), settings, [page("https://news-one.example/a")])
    assert counts["claims"] == 0 and counts["rejected"] == 3


def test_foreign_owner_creates_org_with_share(con, settings, tmp_path):
    untraced_ag(con)
    text = "Kar-Tess Holding is the largest shareholder of Coca-Cola HBC AG with 23.3% of shares."
    answer = {"relation": "owner", "object_name": "Kar-Tess Holding", "object_type": "company",
              "object_country": "CY", "share": 23.3, "quote": text}
    http = mock_http(tmp_path, {"https://www.example.com/x": (200, html(text), HTML)})
    gaps.run(con, http, FakeLlm(claims=[answer]), settings, [page("https://www.example.com/x")])
    row = con.execute("SELECT object, share_exact FROM claim WHERE relation = 'owner'").fetchone()
    assert row["object"].startswith("org:nm:CY:") and row["share_exact"] == 23.3


def test_person_named_as_foreign_company_is_rejected(con, settings, tmp_path):
    untraced_ag(con)
    text = "Coca-Cola HBC AG is wholly owned by John Smith according to the latest filing."
    answer = {"relation": "owner", "object_name": "John Smith", "object_type": "company", "object_country": "CY",
              "quote": text}
    http = mock_http(tmp_path, {"https://www.example.com/x": (200, html(text), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=[answer]), settings, [page("https://www.example.com/x")])
    assert counts["claims"] == 0 and counts["rejected"] == 1
    assert con.execute("SELECT COUNT(*) FROM org WHERE name = 'John Smith'").fetchone()[0] == 0


def test_russian_owner_needs_exact_registry_match(con, settings, tmp_path):
    pages = [closed_ao(con)]
    http = mock_http(tmp_path, {pages[0].url: (200, html(CLOSED_QUOTE + ", сообщила компания."), HTML)})
    gaps.run(con, http, FakeLlm(claims=[CLOSED_ANSWER]), settings, pages, resolve_ru=lambda name: None)
    assert con.execute("SELECT COUNT(*) FROM claim WHERE relation = 'owner'").fetchone()[0] == 0
    con.execute("UPDATE org SET gaps_checked_at = NULL")
    parent = lambda name: store.upsert_org(con, store.Org(id="ru:5000000002", name=name, kind="ru", inn="5000000002"))
    gaps.run(con, http, FakeLlm(claims=[CLOSED_ANSWER]), settings, pages, resolve_ru=parent)
    assert con.execute("SELECT object FROM claim WHERE relation = 'owner'").fetchone()[0] == "org:ru:5000000002"


OWN_URL = "https://www.zakrytoe.example/o-kompanii/"
OWN_QUOTE = "Компания входит в группу ООО «Родитель»"
OWN_PAGE = html("О компании. " + OWN_QUOTE + ". Акции компании обращаются на Московской бирже с 2010 года.")


def test_own_site_page_need_not_name_the_org(con, settings, tmp_path):
    # irkutskenergo.ru/o-kompanii/: «Компания входит в группу ЭН+» — юрлицо названо самим сайтом, не цитатой
    closed_ao(con)
    http = mock_http(tmp_path, {OWN_URL: (200, OWN_PAGE, HTML)})
    answer = {**CLOSED_ANSWER, "quote": OWN_QUOTE}
    parent = lambda name: store.upsert_org(con, store.Org(id="ru:5000000002", name=name, kind="ru", inn="5000000002"))
    other_site = page(OWN_URL, org="ru:5000000004", kind="company_report")
    counts = gaps.run(con, http, FakeLlm(claims=[answer]), settings, [other_site], resolve_ru=parent)
    assert counts["unmentioned"] == 1 and counts["claims"] == 0
    own = page(OWN_URL, org="ru:5000000004", kind="company_report", own_site=True)
    counts = gaps.run(con, http, FakeLlm(claims=[answer]), settings, [own], resolve_ru=parent)
    assert counts["claims"] == 1 and counts["unmentioned"] == 0
    assert con.execute("SELECT object FROM claim WHERE relation = 'owner'").fetchone()[0] == "org:ru:5000000002"


def test_own_site_keeps_the_other_rules(con, settings, tmp_path):
    closed_ao(con)
    http = mock_http(tmp_path, {OWN_URL: (200, OWN_PAGE, HTML)})
    answers = [
        {**CLOSED_ANSWER, "quote": "Компания входит в группу ООО «Сосед»"},                    # цитаты нет на странице
        {**CLOSED_ANSWER, "object_name": "ООО «Сосед»", "quote": OWN_QUOTE},                  # не называет владельца
        {"relation": "owner", "object_name": "", "object_type": "person", "quote": OWN_QUOTE},  # физлицо
        # биржа: цитата должна называть юрлицо полностью — иначе биржа группы перешла бы к дочке
        {"relation": "listed", "object_name": "", "object_type": "company",
         "quote": "Акции компании обращаются на Московской бирже"},
    ]
    counts = gaps.run(con, http, FakeLlm(claims=answers), settings,
                      [page(OWN_URL, org="ru:5000000004", kind="company_report", own_site=True)],
                      resolve_ru=lambda name: None)
    assert counts["rejected"] == 4 and counts["claims"] == 0


def test_owner_sharing_one_word_with_the_quote_is_rejected(con, settings, tmp_path):
    # в цитате должно быть каждое значимое слово названия владельца: у «ООО «Продукты Севера»» с цитатой общее
    # только слово «Продукты» — иначе звено ушло бы на чужую компанию
    pages = [closed_ao(con)]
    quote = "Акционером АО «Закрытое» является ООО «Вимм-Билль-Данн Продукты Питания»"
    http = mock_http(tmp_path, {pages[0].url: (200, html(quote + "."), HTML)})
    answers = [{**CLOSED_ANSWER, "object_name": "ООО «Продукты Севера»", "quote": quote},
               {**CLOSED_ANSWER, "object_name": "ООО «Вимм-Билль-Данн Продукты Питания»", "quote": quote}]
    asked = []
    counts = gaps.run(con, http, FakeLlm(claims=answers), settings, pages, resolve_ru=asked.append)
    assert counts["rejected"] == 1 and asked == ["ООО «Вимм-Билль-Данн Продукты Питания»"]


def test_registry_failure_is_an_error_and_org_is_retried(con, settings, tmp_path):
    # сбой ЕГРЮЛ при поиске владельца — не «юрлицо не нашлось»: страница не считается прочитанной на 30 дней
    pages = [closed_ao(con)]
    http = mock_http(tmp_path, {pages[0].url: (200, html(CLOSED_QUOTE + "."), HTML)})

    def down(name):
        raise EgrulError("egrul.nalog.ru: HTTP 502")

    counts = gaps.run(con, http, FakeLlm(claims=[CLOSED_ANSWER]), settings, pages, resolve_ru=down)
    assert counts["errors"] == 1 and counts["claims"] == 0
    assert con.execute("SELECT gaps_checked_at FROM org WHERE id = 'ru:5000000004'").fetchone()[0] is None
    assert con.execute("SELECT COUNT(*) FROM source WHERE kind = 'press'").fetchone()[0] == 0


def test_malformed_registry_candidate_is_rejected_not_fatal(con, settings, tmp_path):
    pages = [closed_ao(con)]
    http = mock_http(tmp_path, {pages[0].url: (200, html(CLOSED_QUOTE + "."), HTML)})
    rows = [{"c": "ООО \"РОДИТЕЛЬ\"", "n": "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ \"РОДИТЕЛЬ\"", "i": "50000000AB",
             "k": "ul"}]
    egrul = FakeEgrul(searches={"родитель": rows})
    counts = gaps.run(con, http, FakeLlm(claims=[CLOSED_ANSWER]), settings, pages,
                      resolve_ru=lambda name: manufacturers.exact_org(con, egrul, name))
    assert counts["claims"] == 0 and counts["orgs"] == 1
    assert con.execute("SELECT gaps_checked_at FROM org WHERE id = 'ru:5000000004'").fetchone()[0] is not None


def test_broken_write_of_one_org_does_not_stop_the_queue(con, settings, tmp_path, monkeypatch):
    # сбой записи (StoreError, ошибка sqlite) у одного юрлица ронял весь шаг: юрлица дальше по очереди не читались
    untraced_ag(con)
    closed = closed_ao(con)
    listed = page("https://news-one.example/a")
    http = mock_http(tmp_path, {closed.url: (200, html(CLOSED_QUOTE + "."), HTML),
                                listed.url: (200, html(PAGE_LISTED), HTML)})
    real_save = gaps.save

    def save(con, org, page, *args):
        if org["id"] == "ru:5000000004":
            raise store.StoreError("доля вне 0..100: 120")
        return real_save(con, org, page, *args)

    monkeypatch.setattr(gaps, "save", save)
    llm = FakeLlm(claims=lambda user: [CLOSED_ANSWER] if "Закрытое" in user else [LISTED_ANSWER])
    counts = gaps.run(con, http, llm, settings, [closed, listed], resolve_ru=lambda name: None)
    assert counts["errors"] == 1 and counts["claims"] == 1 and counts["orgs"] == 2
    row = con.execute("SELECT outcome, detail FROM owner_page_check WHERE org_id = 'ru:5000000004'").fetchone()
    assert tuple(row) == ("error", "StoreError")
    assert con.execute("SELECT gaps_checked_at FROM org WHERE id = 'ru:5000000004'").fetchone()[0] is None


def test_egrul_captcha_stops_without_losing_the_org(con, settings, tmp_path):
    pages = [closed_ao(con)]
    http = mock_http(tmp_path, {pages[0].url: (200, html(CLOSED_QUOTE + "."), HTML)})
    egrul = FakeEgrul(limit_after=0)
    counts = gaps.run(con, http, FakeLlm(claims=[CLOSED_ANSWER]), settings, pages,
                      resolve_ru=lambda name: manufacturers.exact_org(con, egrul, name))
    assert counts["stopped"] == 1
    assert con.execute("SELECT gaps_checked_at FROM org WHERE id = 'ru:5000000004'").fetchone()[0] is None


def test_registry_owned_orgs_are_skipped(con, settings, tmp_path):
    untraced_ag(con)
    store.upsert_org(con, store.Org(id="ru:7701215046", name="М", kind="ru", inn="7701215046"))
    sid = store.add_source(con, url="https://egrul.nalog.ru/#inn=7701215046", kind="registry", publisher="egrul",
                           content=b"y")
    store.add_claim(con, subject="org:ru:7701215046", relation="owner", obj=f"org:{AG}", source_id=sid,
                    method="parser")
    store.add_claim(con, subject="org:ru:7701215046", relation="chain_end", obj="end:not_researched",
                    source_id=sid, method="parser")
    http = mock_http(tmp_path, {"https://www.coca-colahellenic.com/en/investors": (200, html(PAGE_LISTED), HTML)})
    pages = [page("https://www.coca-colahellenic.com/en/investors", kind="company_report"),
             page("https://www.coca-colahellenic.com/en/investors", org="ru:7701215046")]
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, pages)
    assert counts["orgs"] == 1 and counts["not_gap"] == 1  # страница юрлица без открытого конца не читается молча


def test_owner_of_an_older_registry_snapshot_does_not_hide_the_gap(con, settings):
    # в старой выписке был участник, в новой — «акционеры не раскрываются»: юрлицо снова в очереди
    store.upsert_org(con, store.Org(id="ru:5000000004", name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"))
    url = "https://egrul.nalog.ru/#inn=5000000004"
    sid = store.add_source(con, url=url, kind="registry", publisher="egrul", content=b"old")
    store.add_claim(con, subject="org:ru:5000000004", relation="owner", obj=f"org:{AG}", source_id=sid,
                    method="parser")
    clock.set_now(clock.now() + dt.timedelta(days=7))
    closed_ao(con)
    assert [o["id"] for o in gaps.gap_orgs(con)] == ["ru:5000000004"]


def test_refuted_registry_owner_does_not_hide_the_gap(con, settings):
    closed_ao(con)
    sid = con.execute("SELECT source_id FROM claim").fetchone()[0]
    claim_id = store.add_claim(con, subject="org:ru:5000000004", relation="owner", obj=f"org:{AG}", source_id=sid,
                               method="parser")
    assert gaps.gap_orgs(con) == []
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, ?, 'refuted')",
                (claim_id, clock.now_iso()))
    assert [o["id"] for o in gaps.gap_orgs(con)] == ["ru:5000000004"]


def test_pages_cut_at_the_llm_limit_are_counted(con, settings, tmp_path):
    untraced_ag(con)
    long_page = html(PAGE_LISTED + " " + "Прочие новости компании. " * 1000)
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, long_page, HTML),
                                "https://news-two.example/b": (200, html(PAGE_LISTED), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
                      [page("https://news-one.example/a"), page("https://news-two.example/b")])
    assert counts["truncated"] == 1 and counts["pages"] == 2


def test_unreachable_pages_are_errors_and_org_is_retried(con, settings, tmp_path):
    untraced_ag(con)
    http = mock_http(tmp_path, {"https://gone.example/a": (404, b"", HTML),
                                "https://cf.example/b": (403, CHALLENGE, HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
                      [page("https://gone.example/a"), page("https://cf.example/b")])
    assert counts["errors"] == 2 and counts["pages"] == 0 and counts["claims"] == 0 and counts["orgs"] == 1
    assert con.execute("SELECT gaps_checked_at FROM org").fetchone()[0] is None


@pytest.mark.parametrize("status", [200, 403, 503])
def test_cloudflare_challenge_is_named(tmp_path, status):
    # 503 («I'm Under Attack») Http повторяет и бросает FetchError — признак проверки браузера не теряется
    http = mock_http(tmp_path, {"https://cf.example/b": (status, CHALLENGE, HTML)})
    with pytest.raises(gaps.PageError, match=f"HTTP {status} — проверка браузера Cloudflare"):
        gaps.page_text(http, "https://cf.example/b")


def test_plain_503_is_not_called_cloudflare(tmp_path):
    http = mock_http(tmp_path, {"https://busy.example/b": (503, b"Service Unavailable", HTML)})
    with pytest.raises(gaps.PageError) as err:
        gaps.page_text(http, "https://busy.example/b")
    assert str(err.value) == "https://busy.example/b: HTTP 503"


def test_page_without_the_org_name_is_not_sent_to_llm_and_org_is_retried(con, settings, tmp_path):
    # заглушка с кодом 200 (проверка браузера, стена cookie, SPA) или чужая страница: утверждения по ней не будет
    untraced_ag(con)
    http = mock_http(tmp_path, {"https://site.example/a": (200, html("Checking your browser before accessing."), HTML)})
    llm = FakeLlm(claims=[LISTED_ANSWER])
    counts = gaps.run(con, http, llm, settings, [page("https://site.example/a")])
    assert counts["unmentioned"] == 1 and counts["errors"] == 0 and llm.calls == []
    assert con.execute("SELECT gaps_checked_at FROM org").fetchone()[0] is None


def test_redirect_loop_is_an_error_not_a_crash(con, settings, tmp_path):
    untraced_ag(con)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": str(request.url)})

    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, [page("https://loop.example/a")])
    assert counts["errors"] == 1 and counts["pages"] == 0


def test_llm_gateway_failure_is_an_error_and_org_is_retried(con, settings, tmp_path):
    untraced_ag(con)

    def down(user):
        raise LlmError("шлюз ответил HTTP 502")

    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=down), settings, [page("https://news-one.example/a")])
    assert counts["errors"] == 1 and counts["claims"] == 0
    assert con.execute("SELECT gaps_checked_at FROM org").fetchone()[0] is None


@pytest.mark.parametrize("name", ["Coca-Cola HBC Holdings B.V.", 'АО "ВБД"'])
def test_listing_needs_the_full_name_of_the_org(con, settings, tmp_path, name):
    # дочка с общим словом в названии и юрлицо с коротким названием не получают биржу материнской компании
    store.upsert_org(con, store.Org(id="xx:NL:58229906", name=name, kind="foreign", country="NL"))
    sid = store.add_source(con, url="https://api.gleif.org/y", kind="registry", publisher="gleif", content=b"{}")
    store.add_claim(con, subject="org:xx:NL:58229906", relation="chain_end", obj="end:foreign_untraced",
                    source_id=sid, method="parser")
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
                      [page("https://news-one.example/a", org="xx:NL:58229906")])
    assert counts["claims"] == 0 and counts["rejected"] + counts["unmentioned"] == 1


def test_robots_disallow_is_counted_as_blocked(con, settings, tmp_path):
    untraced_ag(con)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, content=html(PAGE_LISTED), headers={"content-type": HTML})

    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, [page("https://site.example/private/x")])
    assert counts["blocked"] == 1 and counts["errors"] == 0 and counts["pages"] == 0


def test_orgs_without_pages_are_counted_and_skipped(con, settings, tmp_path):
    untraced_ag(con)
    closed_ao(con)
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML)})
    counts = gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, [page("https://news-one.example/a")])
    assert counts["orgs"] == 1 and counts["no_pages"] == 1
    assert con.execute("SELECT gaps_checked_at FROM org WHERE id = 'ru:5000000004'").fetchone()[0] is None


def checks(con):
    return {r["url"]: dict(r) for r in con.execute("SELECT * FROM owner_page_check")}


def test_every_page_outcome_is_recorded(con, settings, tmp_path):
    # итог страницы — для очереди ручного пополнения (owner-pages-queue): какой адрес что дал в последний раз
    untraced_ag(con)

    def handler(request):
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        if url.startswith("https://gone.example/"):
            return httpx.Response(404)
        if url.startswith("https://stub.example/"):
            return httpx.Response(200, content=html("Checking your browser."), headers={"content-type": HTML})
        if url == REPORT_URL:
            return httpx.Response(200, content=annual_report(), headers={"content-type": "application/zip"})
        return httpx.Response(200, content=html(PAGE_LISTED + " Chairman Ivan Ivanov."),
                              headers={"content-type": HTML})

    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    pages = [page("https://ok.example/a"), page("https://none.example/b"), page("https://site.example/private/c"),
             page("https://gone.example/d"), page("https://stub.example/e"),
             page(REPORT_URL, kind="company_report", text_from="Swiss statutory reporting 2031")]
    for p in pages:
        con.execute("UPDATE org SET gaps_checked_at = NULL")
        gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER] if p.url == "https://ok.example/a" else []), settings, [p])
    rows = checks(con)
    assert {url: r["outcome"] for url, r in rows.items()} == {
        "https://ok.example/a": "claims", "https://none.example/b": "no_claims",
        "https://site.example/private/c": "blocked", "https://gone.example/d": "error",
        "https://stub.example/e": "unmentioned", REPORT_URL: "text_from"}
    assert all(r["org_id"] == AG and r["checked_at"] == "2026-10-08T12:00:00+00:00" for r in rows.values())
    assert rows["https://gone.example/d"]["detail"] == "https://gone.example/d: HTTP 404"
    assert "text_from" in rows[REPORT_URL]["detail"]
    assert find_leaks(db.dump_text(con), ["Ivan Ivanov"]) == []  # детали — без текста страницы


def test_llm_failure_outcome_keeps_only_the_error_type(con, settings, tmp_path):
    untraced_ag(con)

    def down(user):
        raise LlmError("шлюз ответил: владелец — Ivan Ivanov")

    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(PAGE_LISTED), HTML)})
    gaps.run(con, http, FakeLlm(claims=down), settings, [page("https://news-one.example/a")])
    row = checks(con)["https://news-one.example/a"]
    assert (row["outcome"], row["detail"]) == ("llm_error", "LlmError")


def test_reread_of_the_same_page_keeps_the_claims_outcome_and_marks_truncated(con, settings, tmp_path):
    # та же версия страницы через 30 дней новых строк claim не даёт — итог всё равно «записаны утверждения»
    untraced_ag(con)
    long_page = html(PAGE_LISTED + " " + "Прочие новости компании. " * 1000)
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, long_page, HTML)})
    for _ in range(2):
        con.execute("UPDATE org SET gaps_checked_at = NULL")
        gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings, [page("https://news-one.example/a")])
    row = checks(con)["https://news-one.example/a"]
    assert row["outcome"] == "claims" and row["truncated"] == 1


def test_pages_leave_no_copies_or_cache_and_no_persons(con, settings, tmp_path):
    untraced_ag(con)
    text = PAGE_LISTED + " Chairman Ivan Ivanov said the listing continues."
    http = mock_http(tmp_path, {"https://news-one.example/a": (200, html(text), HTML)})
    assert gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
                    [page("https://news-one.example/a")])["claims"] == 1
    assert not (settings.cache_dir / "copies").exists() and not (settings.cache_dir / "http").exists()
    assert find_leaks(db.dump_text(con), ["Ivan Ivanov"]) == []


def test_page_evidence_needs_an_organisation_or_specific_marker():
    def accepted(name, kind="company", relation="owner", country="RU", extra=""):
        quote = f"АО Закрытое сообщает о владельце {name} {extra}"
        claim = gaps.ExtractedClaim(relation, name, kind, country, None, None, quote)
        return gaps.accept(claim, quote, ["АО Закрытое"], own_site=True)

    for name, country in [("Иванов Иван Иванович", "RU"), ("ИП Иванов Foods", "BY"),
                          ("ТОО Фудс 123456789012", "KZ")]:
        assert not accepted(name, country=country)
        assert not accepted(name, relation="owner_ended", country=country, extra="перестал владеть")
    assert accepted("МКПАО ЭН+", country=None)
    assert not accepted("", relation="listed")
    assert accepted("", relation="listed", extra="listed on MOEX")
    for kind, marker in [("state", "государство"), ("fund", "ПИФ")]:
        assert not accepted("", kind)
        assert not accepted("", kind, extra=marker + " перестало владеть")
        assert accepted("", kind, extra=marker)


def test_missing_country_routes_to_egrul_and_page_kind_has_one_digest(con, settings, tmp_path):
    original = closed_ao(con)
    target = lambda name: store.upsert_org(con, store.Org("ru:5000000002", name, "ru", inn="5000000002"))
    for kind in ("press", "company_report", "company_report"):
        p = page(original.url, org=original.org, kind=kind)
        con.execute("UPDATE org SET gaps_checked_at=NULL")
        http = mock_http(tmp_path, {p.url: (200, html(CLOSED_QUOTE), HTML)})
        gaps.run(con, http, FakeLlm(claims=[{**CLOSED_ANSWER, "object_country": None}]), settings, [p], resolve_ru=target)
        row = con.execute("SELECT s.kind, p.outcome FROM owner_page_version v JOIN owner_page_check p "
                          "USING(org_id, url, checked_at) JOIN source s ON s.url=v.url AND s.content_sha256=v.sha").fetchone()
        assert tuple(row) == (kind, "claims")
    assert {r[0] for r in con.execute("SELECT object FROM claim WHERE relation='owner'")} == {"org:ru:5000000002"}
