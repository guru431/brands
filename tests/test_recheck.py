"""Шаг recheck (спецификация 2б, 7.5): перепроверка по видам источников, claim_check, снятие только по опровержению."""
import dataclasses
import datetime as dt
from types import SimpleNamespace

import pytest

from brands import clock, notify, ocr, resolve, store
from brands.llm import LlmBadOutput
from brands.owner_pages import OwnerPage
from brands.sources.gleif import LeiRecord, Parent
from brands.steps import foreign, gaps, manufacturers, owners, recheck, shelf
from fakes import FakeEgrul, FakeGirbo, FakeGleif, FakeLlm, mock_http
from samples import (EGRUL_SEARCH_SADY, LEI_AG, LEI_BV, LISTED_ANSWER, PAGE_LISTED, egrul_fixture, egrul_owned_by,
                     declare_pair, egrul_text, esef_package, magnit_catalog, magnit_routes, shelf_pair, tiny_pdf,
                     upsert_ru_org)

GLEIF_BV_RECORD = LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")
GLEIF_AG_RECORD = LeiRecord(LEI_AG, "Coca-Cola HBC AG", "CH", "CHE-000.000.001")

MULTON = "org:ru:7701215046"
AG = "org:xx:CH:CHE-000.000.001"
NEWS = ("https://news-one.example/a", "https://news-two.example/b")
HTML = "text/html; charset=utf-8"


def html(text: str) -> bytes:
    return f"<html><body><p>{text}</p></body></html>".encode("utf-8")


def write_pages(settings, *pages: OwnerPage) -> list[OwnerPage]:
    """owner-pages.toml теста (фикстура settings подменяет путь): перепроверка читает только страницы из файла."""
    lines = []
    for p in pages:
        lines += ["[[page]]", f'org = "{p.org}"', f'url = "{p.url}"', f'kind = "{p.kind}"']
        lines += [f'pdf_pages = "{p.pdf_pages}"'] if p.pdf_pages else []
        lines += ["own_site = true"] if p.own_site else []
        lines += [f'text_from = "{p.text_from}"'] if p.text_from else []
        if p.subsidiary_of:
            lines += ['subsidiary_of = {{ name = "{}", country = "{}" }}'.format(*p.subsidiary_of)]
    settings.owner_pages_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list(pages)


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(notify, "send", lambda text: messages.append(text) or True)
    return messages


def ctx(settings, **sources):
    defaults = dict(egrul=FakeEgrul(), gleif=FakeGleif(), http=None, llm=FakeLlm())
    return SimpleNamespace(settings=settings, **{**defaults, **sources})


def queue(con, *keys):
    for key in keys:
        con.execute("INSERT INTO recheck(edge_key, requested_at) VALUES (?, ?)", (key, clock.now_iso()))


def published(con, settings) -> set[str]:
    assert resolve.run(con, settings, accept_held=True).status == "ok"
    build = resolve.latest_ok_build(con)
    return {f"{s}|{r}|{o}" for s, r, o in con.execute(
        "SELECT subject, relation, object FROM published_edge WHERE build_id = ?", (build,))}


def checks(con) -> list[str]:
    return [r[0] for r in con.execute("SELECT result FROM claim_check ORDER BY id")]


def multon_with_old_owner(con, settings):
    """«Мултон»: прежний снимок ЕГРЮЛ называл владельцем ООО «Ю002»; свежая выписка — нидерландский холдинг."""
    store.upsert_org(con, store.Org(id="ru:7701215046", name="ООО «Мултон Партнерс»", kind="ru", inn="7701215046"))
    owners.run(con, FakeEgrul(companies={"7701215046": egrul_owned_by("7701215046", "5000000002")}), settings)
    con.execute("UPDATE source SET retrieved_at = '2026-09-01T00:00:00+00:00'")
    return f"{MULTON}|owner|org:ru:5000000002"


def test_registry_link_refuted_by_fresh_extract_disappears(con, settings, sent):
    key = multon_with_old_owner(con, settings)
    assert key in published(con, settings)
    queue(con, key)
    counts = recheck.run(con, ctx(settings, egrul=FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")})))
    assert counts["refuted"] == 1 and checks(con) == ["refuted"]
    edges = published(con, settings)
    assert key not in edges and f"{MULTON}|owner|org:xx:NL:58229906" in edges
    assert 'ООО "МУЛТОН ПАРТНЕРС": владелец — ООО "Ю002"' in sent[0]  # название — из свежей выписки
    assert tuple(con.execute("SELECT result FROM recheck").fetchone()) == ("refuted",)
    from brands.steps import reports
    status = reports.status(con, settings.reports_dir)
    assert status["corrections_pending"] == 1 and status["verified_last_7_days"] == 1
    assert recheck.record_publication(con, 2, 1) == 1
    status = reports.status(con, settings.reports_dir)
    assert status["corrections_pending"] == 0 and status["corrections_published"] == 1
    correction, = status["corrections"]
    assert correction["published_build"] == 2 and correction["published_at"] and correction["change_id"]


def test_registry_link_confirmed_and_rechecked_date_written(con, settings, sent):
    store.upsert_org(con, store.Org(id="ru:7701215046", name="М", kind="ru", inn="7701215046"))
    egrul = FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")})
    owners.run(con, egrul, settings)
    key = f"{MULTON}|owner|org:xx:NL:58229906"
    queue(con, key)
    assert recheck.run(con, ctx(settings, egrul=egrul))["confirmed"] == 1
    assert checks(con) == ["confirmed"] and key in published(con, settings) and sent == []


def test_unavailable_source_keeps_the_link(con, settings):
    key = multon_with_old_owner(con, settings)
    queue(con, key)
    assert recheck.run(con, ctx(settings))["unavailable"] == 1  # ИНН не найден — EgrulError
    assert key in published(con, settings)


def test_check_rows_and_queue_mark_are_written_together(con, settings):
    # строки claim_check без отметки в очереди: после сбоя следующий запуск перепроверил бы звено и задвоил их
    key = multon_with_old_owner(con, settings)
    queue(con, key)
    assert recheck.check_edge(con, key, ctx(settings)) == "unavailable"
    assert checks(con) == ["unavailable"]
    assert tuple(con.execute("SELECT result FROM recheck WHERE done_at IS NOT NULL").fetchone()) == ("unavailable",)


def test_failed_check_keeps_only_the_exception_type(con, settings, monkeypatch):
    # в тексте исключения бывает содержимое страницы или ответ модели — а в них имена людей
    key = multon_with_old_owner(con, settings)
    queue(con, key)

    def broken(*_):
        raise ValueError("Петров Пётр Петрович")

    monkeypatch.setattr(recheck, "check_claim", broken)
    assert recheck.check_edge(con, key, ctx(settings)) == "unavailable"
    assert [r[0] for r in con.execute("SELECT detail FROM claim_check")] == ["ошибка перепроверки: ValueError"]


def test_captcha_keeps_the_queue(con, settings):
    key = multon_with_old_owner(con, settings)
    queue(con, key)
    assert recheck.run(con, ctx(settings, egrul=FakeEgrul(limit_after=0)))["stopped"] == 1
    assert con.execute("SELECT done_at FROM recheck").fetchone()[0] is None and checks(con) == []


def press_listing(con, settings, tmp_path):
    """«Coca-Cola HBC AG торгуется на бирже» — по двум статьям прессы, собрано шагом gaps."""
    store.upsert_org(con, store.Org(id="xx:CH:CHE-000.000.001", name="Coca-Cola HBC AG", name_en="Coca-Cola HBC AG",
                                    kind="foreign", country="CH"))
    sid = store.add_source(con, url="https://api.gleif.org/x", kind="registry", publisher="gleif", content=b"{}")
    store.add_claim(con, subject=AG, relation="chain_end", obj="end:foreign_untraced", source_id=sid, method="parser")
    http = mock_http(tmp_path / "gaps", {url: (200, html(PAGE_LISTED), HTML) for url in NEWS})
    gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
             write_pages(settings, *(OwnerPage(AG[4:], url, "press", None, "") for url in NEWS)))
    return f"{AG}|chain_end|end:public_company"


def test_press_link_confirmed_when_pages_still_say_it(con, settings, tmp_path):
    key = press_listing(con, settings, tmp_path)
    queue(con, key)
    http = mock_http(tmp_path / "now", {url: (200, html(PAGE_LISTED), HTML) for url in NEWS})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[LISTED_ANSWER])))["confirmed"] == 1


def test_press_link_refuted_when_pages_no_longer_say_it(con, settings, sent, tmp_path):
    key = press_listing(con, settings, tmp_path)
    assert key in published(con, settings)
    queue(con, key)
    page = html("Coca-Cola HBC AG перенесла головной офис.")  # юрлицо названо, биржи нет
    http = mock_http(tmp_path / "now", {url: (200, page, HTML) for url in NEWS})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[])))["refuted"] == 1
    edges = published(con, settings)
    assert key not in edges and f"{AG}|chain_end|end:foreign_untraced" in edges  # вернулся реестровый конец


def test_press_page_without_the_org_name_is_unavailable_and_keeps_the_link(con, settings, tmp_path):
    # заглушка с кодом 200 (проверка браузера, стена cookie) звено не опровергает
    key = press_listing(con, settings, tmp_path)
    queue(con, key)
    stub = html("Checking your browser before accessing.")
    http = mock_http(tmp_path / "now", {url: (200, stub, HTML) for url in NEWS})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[])))["unavailable"] == 1
    assert key in published(con, settings)


def test_llm_output_is_not_stored_in_check_details(con, settings, tmp_path):
    # ответ модели может пересказать страницу с именами людей — в базу идёт только тип ошибки
    key = press_listing(con, settings, tmp_path)
    queue(con, key)

    def chatty(user):
        raise LlmBadOutput("в ответе нет JSON-объекта: 'Владелец — Иван Иванов'")

    http = mock_http(tmp_path / "now", {url: (200, html(PAGE_LISTED), HTML) for url in NEWS})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=chatty)))["unavailable"] == 1
    assert all("Иван" not in r[0] for r in con.execute("SELECT detail FROM claim_check"))


def test_press_owner_confirmed_when_llm_names_russian_owner_without_legal_form(con, settings, tmp_path):
    # при сборе российский владелец находится по названию без ОПФ (org_query); в базе — название из выписки
    store.upsert_org(con, store.Org(id="ru:5000000009", name="Соки", kind="ru", inn="5000000009"))
    store.upsert_org(con, store.Org(id="ru:7701215046", name='ООО "МУЛТОН ПАРТНЕРС"', kind="ru", inn="7701215046"))
    page, quote = "Новости. Соки принадлежит компании Мултон Партнерс с 2020 года.", "Соки принадлежит компании Мултон Партнерс"
    sid = store.add_source(con, url="https://news.example/soki", kind="press", publisher="news.example", content=b"x")
    store.add_claim(con, subject="org:ru:5000000009", relation="owner", obj=MULTON, source_id=sid, method="llm",
                    quote="q")
    write_pages(settings, OwnerPage("ru:5000000009", "https://news.example/soki", "press", None, ""))
    queue(con, f"org:ru:5000000009|owner|{MULTON}")
    answer = {"relation": "owner", "object_name": "Мултон Партнерс", "object_type": "company", "object_country": "RU",
              "quote": quote}
    http = mock_http(tmp_path, {"https://news.example/soki": (200, html(page), HTML)})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[answer])))["confirmed"] == 1


def test_press_owner_without_the_object_org_is_unavailable(con, settings, tmp_path):
    # юрлица-владельца нет в базе: сравнить страницу не с чем — это не «страница больше не подтверждает»
    store.upsert_org(con, store.Org(id="ru:5000000009", name="Соки", kind="ru", inn="5000000009"))
    page = "Новости. Соки принадлежит компании Мултон Партнерс с 2020 года."
    sid = store.add_source(con, url="https://news.example/soki", kind="press", publisher="news.example", content=b"x")
    store.add_claim(con, subject="org:ru:5000000009", relation="owner", obj=MULTON, source_id=sid, method="llm",
                    quote="q")
    write_pages(settings, OwnerPage("ru:5000000009", "https://news.example/soki", "press", None, ""))
    queue(con, f"org:ru:5000000009|owner|{MULTON}")
    answer = {"relation": "owner", "object_name": "Мултон Партнерс", "object_type": "company", "object_country": "RU",
              "quote": "Соки принадлежит компании Мултон Партнерс"}
    http = mock_http(tmp_path, {"https://news.example/soki": (200, html(page), HTML)})
    counts = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[answer])))
    assert counts["unavailable"] == 1 and counts["refuted"] == 0


BV_ORG, BV_URL = "xx:NL:58229906", "https://www.coca-colahellenic.example/structure"
BV_OWNER = f"org:{BV_ORG}|owner|org:nm:CH:cocacolahbcag"


def bv_page(share) -> str:
    return f"Coca-Cola HBC Holdings B.V. is {'' if share is None else f'{share}% '}owned by Coca-Cola HBC AG"


def bv_answer(share, quote: str) -> dict:
    return {"relation": "owner", "object_name": "Coca-Cola HBC AG", "object_type": "company", "object_country": "CH",
            "share": share, "quote": quote}


def bv_owner(con, settings, tmp_path, text: str, share, *, legacy_share=None) -> str:
    """Coca-Cola HBC Holdings B.V. → Coca-Cola HBC AG со страницы группы (шаг gaps): LLM прочла долю share."""
    store.upsert_org(con, store.Org(id=BV_ORG, name="Coca-Cola HBC Holdings B.V.", kind="foreign", country="NL"))
    store.add_claim(con, subject=f"org:{BV_ORG}", relation="chain_end", obj="end:foreign_untraced", method="parser",
                    source_id=store.add_source(con, url="https://api.gleif.org/bv", kind="registry",
                                               publisher="gleif", content=b"{}"))
    pages = write_pages(settings, OwnerPage(BV_ORG, BV_URL, "company_report", None, ""))
    gaps.run(con, mock_http(tmp_path / "gaps", {BV_URL: (200, html(text + "."), HTML)}),
             FakeLlm(claims=[bv_answer(share, text)]), settings, pages)
    if legacy_share is not None:
        con.execute("UPDATE claim SET share_exact = ? WHERE subject = ? AND relation = 'owner'",
                    (legacy_share, f"org:{BV_ORG}"))
    queue(con, BV_OWNER)
    clock.set_now(clock.now() + dt.timedelta(days=1))
    return BV_OWNER


def published_share(con, key):
    subject, relation, obj = key.split("|")
    row = con.execute("SELECT share_exact FROM published_edge WHERE build_id = ? AND subject = ? AND relation = ? "
                      "AND object = ?", (resolve.latest_ok_build(con), subject, relation, obj)).fetchone()
    return row[0] if row else "нет звена"


def owner_claims(con, subject) -> int:
    return con.execute("SELECT count(*) FROM claim WHERE subject = ? AND relation = 'owner'", (subject,)).fetchone()[0]


def test_press_share_complaint_new_page_version_replaces_the_share(con, settings, sent, tmp_path):
    # жалоба на долю: акционер тот же, а доля на странице теперь 20% — старое утверждение опровергнуто, новая версия
    # страницы записана, и сборка публикует 20% вместо 100%
    key = bv_owner(con, settings, tmp_path, bv_page(100), 100)
    assert key in published(con, settings) and published_share(con, key) == 100
    http = mock_http(tmp_path / "now", {BV_URL: (200, html(bv_page(20) + "."), HTML)})
    counts = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[bv_answer(20, bv_page(20))])))
    assert counts["refuted"] == 1
    assert tuple(con.execute("SELECT result FROM recheck").fetchone()) == ("refuted",)
    detail = con.execute("SELECT detail FROM claim_check").fetchone()[0]
    assert "доля на странице — 20% вместо 100%" in detail and "записано утверждений: 1" in detail
    published(con, settings)
    assert published_share(con, key) == 20
    # звено не снимается, а выходит с новой долей — так и в сообщении владельцу
    assert "доля исправлена по новой версии источника — 1" in sent[0] and "снимутся" not in sent[0]


def test_notification_is_retried_without_rechecking_the_sources(con, settings, tmp_path, monkeypatch):
    key = bv_owner(con, settings, tmp_path, bv_page(100), 100)
    http = mock_http(tmp_path / "notice", {BV_URL: (200, html(bv_page(20) + "."), HTML)})
    monkeypatch.setattr(notify, "send", lambda _: False)
    result = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[bv_answer(20, bv_page(20))])))
    assert result["refuted"] == 1 and con.execute("SELECT edge_key FROM recheck_notice").fetchone()[0] == key
    monkeypatch.setattr(notify, "send", lambda _: True)
    assert recheck.run(con, ctx(settings))["edges"] == 0
    assert con.execute("SELECT COUNT(*) FROM recheck_notice").fetchone()[0] == 0


def test_notice_waits_for_configuration_then_retries_only_missing_receipt(con, monkeypatch):
    con.execute("INSERT INTO recheck_notice(edge_key, corrected) VALUES ('org:a|owner|org:b', 0)")
    recheck._send_notices(con)
    assert con.execute("SELECT COUNT(*) FROM recheck_notice").fetchone()[0] == 1
    monkeypatch.setenv("TG_BOT_TOKEN", "stub")
    monkeypatch.setenv("TG_CHAT_ID", "42")
    monkeypatch.setattr(notify, "matrix_enabled", lambda: True)
    attempts = []
    monkeypatch.setattr(notify, "send_matrix", lambda text, delivery_id: attempts.append(delivery_id) or False)
    monkeypatch.setattr(notify, "send_telegram", lambda text: attempts.append("telegram") or True)
    recheck._send_notices(con)
    assert con.execute("SELECT channel FROM recheck_notice_sent").fetchone()[0] == "telegram"
    monkeypatch.setattr(notify, "send_matrix", lambda text, delivery_id: attempts.append(delivery_id) or True)
    recheck._send_notices(con)
    assert attempts == ["recheck-1", "telegram", "recheck-1"]
    assert con.execute("SELECT COUNT(*) FROM recheck_notice").fetchone()[0] == 0


def test_press_share_complaint_same_page_text_only_refutes(con, settings, sent, tmp_path):
    # страница не менялась (при сборе LLM ошиблась в доле): источник прежний, нового утверждения нет — доля, которую
    # страница при перечитывании не подтвердила, не публикуется
    key = bv_owner(con, settings, tmp_path, bv_page(20), 20, legacy_share=100)
    assert key in published(con, settings)
    retrieved = con.execute("SELECT retrieved_at FROM source WHERE url = ?", (BV_URL,)).fetchall()
    http = mock_http(tmp_path / "now", {BV_URL: (200, html(bv_page(20) + "."), HTML)})
    counts = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[bv_answer(20, bv_page(20))])))
    assert counts["refuted"] == 1
    detail = con.execute("SELECT detail FROM claim_check").fetchone()[0]
    assert "доля на странице — 20% вместо 100%" in detail and "прежний" in detail
    assert owner_claims(con, f"org:{BV_ORG}") == 1
    assert con.execute("SELECT retrieved_at FROM source WHERE url = ?", (BV_URL,)).fetchall() == retrieved
    assert key not in published(con, settings)
    assert "источник больше не подтверждает — 1" in sent[0] and "этой ночью" not in sent[0]


@pytest.mark.parametrize("read", [20, 100])
def test_gaps_reread_of_the_same_page_keeps_a_refuted_share(con, settings, tmp_path, read):
    # через 31 день gaps читает ту же неизменную страницу: add_source сдвигает retrieved_at источника, но
    # опровергнутая доля 100% не возвращается, пока чтение не повторит её (та же доля — опровержение снято)
    key = bv_owner(con, settings, tmp_path, bv_page(20), 20, legacy_share=100)
    page = {BV_URL: (200, html(bv_page(20) + "."), HTML)}
    llm = FakeLlm(claims=[bv_answer(20, bv_page(20))])
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "now", page), llm=llm))["refuted"] == 1
    clock.set_now(clock.now() + dt.timedelta(days=31))
    gaps.run(con, mock_http(tmp_path / "later", page), FakeLlm(claims=[bv_answer(read, bv_page(20))]), settings,
             [OwnerPage(BV_ORG, BV_URL, "company_report", None, "")])
    assert key not in published(con, settings)
    if read == 20:
        assert con.execute("SELECT detail FROM claim_check ORDER BY id DESC").fetchone()[0] == store.REREAD_DETAIL


@pytest.mark.parametrize("path", ["page", "girbo"])
def test_share_missed_by_one_reading_is_read_again(con, settings, tmp_path, monkeypatch, path):
    # LLM пропустила долю в первом чтении, во втором назвала её: верная доля не опровергается
    if path == "page":
        key = bv_owner(con, settings, tmp_path, bv_page(100), 100)
        answers = iter([bv_answer(None, bv_page(100)), bv_answer(100, bv_page(100))])
        llm = FakeLlm(claims=lambda user: [next(answers)])
        sources = dict(http=mock_http(tmp_path / "now", {BV_URL: (200, html(bv_page(100) + "."), HTML)}))
    else:
        key = girbo_owner(con, monkeypatch)
        answers = iter([{**GIRBO_ANSWER, "share": None}, GIRBO_ANSWER])
        llm = FakeLlm(holders=lambda user: [next(answers)])
        sources = dict(girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}))
    assert recheck.check_edge(con, key, ctx(settings, llm=llm, **sources)) == "confirmed"
    assert len(llm.calls) == 2


@pytest.mark.parametrize("gathered, now, result", [(100, 100, "confirmed"), (None, None, "confirmed"),
                                                   (100, None, "unavailable")])
def test_press_share_is_compared(con, settings, tmp_path, gathered, now, result):
    key = bv_owner(con, settings, tmp_path, bv_page(gathered), gathered)
    http = mock_http(tmp_path / "now", {BV_URL: (200, html(bv_page(gathered) + "."), HTML)})
    assert recheck.check_edge(con, key, ctx(settings, http=http,
                                            llm=FakeLlm(claims=[bv_answer(now, bv_page(gathered))]))) == result
    if result == "unavailable":
        assert "повторной проверки цитаты" in con.execute("SELECT detail FROM claim_check").fetchone()[0]


def test_press_page_gone_is_unavailable_and_keeps_the_link(con, settings, tmp_path):
    key = press_listing(con, settings, tmp_path)
    queue(con, key)
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "now", {})))["unavailable"] == 1  # 404
    assert key in published(con, settings)


PDF_URL = "https://www.coca-colahellenic.com/report.pdf"


def report_pdf_listing(con, settings, tmp_path) -> bytes:
    """«Coca-Cola HBC AG торгуется на бирже» — по годовому отчёту в PDF, страница 2 из записи файла."""
    store.upsert_org(con, store.Org(id=AG[4:], name="Coca-Cola HBC AG", name_en="Coca-Cola HBC AG", kind="foreign",
                                    country="CH"))
    pdf = tiny_pdf("Cover page", PAGE_LISTED, "Appendix")
    http = mock_http(tmp_path / "gaps", {PDF_URL: (200, pdf, "application/pdf")})
    store.add_claim(con, subject=AG, relation="chain_end", obj="end:foreign_untraced", method="parser",
                    source_id=store.add_source(con, url="https://api.gleif.org/x", kind="registry", publisher="gleif",
                                               content=b"{}"))
    gaps.run(con, http, FakeLlm(claims=[LISTED_ANSWER]), settings,
             write_pages(settings, OwnerPage(AG[4:], PDF_URL, "company_report", "2", "")))
    queue(con, f"{AG}|chain_end|end:public_company")
    return pdf


def test_company_report_pdf_is_reread_with_pages_from_the_file(con, settings, tmp_path):
    pdf = report_pdf_listing(con, settings, tmp_path)
    llm = FakeLlm(claims=[LISTED_ANSWER])
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "now", {PDF_URL: (200, pdf, "application/pdf")}),
                                llm=llm))["confirmed"] == 1
    assert "Cover page" not in llm.calls[0][1]


def test_page_removed_from_the_file_is_unavailable_and_not_read(con, settings, tmp_path):
    # без записи файла нет ни pdf_pages, ни own_site: PDF со страниц 1–10 мог бы «опровергнуть» звено
    pdf = report_pdf_listing(con, settings, tmp_path)
    write_pages(settings, OwnerPage("xx:CH:OTHER", PDF_URL, "company_report", "2", ""))  # тот же адрес — у другого
    llm = FakeLlm(claims=[])
    http = mock_http(tmp_path / "now", {PDF_URL: (200, pdf, "application/pdf")})
    assert recheck.run(con, ctx(settings, http=http, llm=llm))["unavailable"] == 1
    assert llm.calls == []
    assert {r[0] for r in con.execute("SELECT detail FROM claim_check")} == {"страницы нет в owner-pages.toml"}


def test_long_report_is_reread_from_the_line_in_the_file(con, settings, tmp_path):
    # годовой отчёт из хранилища регулятора (пакет ESEF): перепроверка читает то же место, что и сбор, — text_from
    bv, url = "xx:NL:58229906", "https://data.fca.org.uk/artefacts/NSM/report.zip"
    row = "Coca-Cola HBC Holdings B.V., Amsterdam 100% 100%"
    report = esef_package(*["Strategic report. Coca-Cola HBC grows."] * 800,
                          "Coca-Cola HBC AG (the 'Company') was incorporated on 19 September 2012.", row)
    answer = {"relation": "owner", "object_name": "Coca-Cola HBC AG", "object_type": "company",
              "object_country": "CH", "share": 100, "quote": row}
    store.upsert_org(con, store.Org(id=bv, name="Coca-Cola HBC Holdings B.V.", kind="foreign", country="NL"))
    store.add_claim(con, subject=f"org:{bv}", relation="chain_end", obj="end:foreign_untraced", method="parser",
                    source_id=store.add_source(con, url="https://api.gleif.org/bv", kind="registry",
                                               publisher="gleif", content=b"{}"))
    pages = write_pages(settings, OwnerPage(bv, url, "company_report", None, "",
                                            text_from="Coca-Cola HBC AG (the 'Company')",
                                            subsidiary_of=("Coca-Cola HBC AG", "CH")))
    gaps.run(con, mock_http(tmp_path / "gaps", {url: (200, report, "application/zip")}), FakeLlm(claims=[answer]),
             settings, pages)
    queue(con, f"org:{bv}|owner|org:nm:CH:cocacolahbcag")
    llm = FakeLlm(claims=[answer])
    http = mock_http(tmp_path / "now", {url: (200, report, "application/zip")})
    assert recheck.run(con, ctx(settings, http=http, llm=llm))["confirmed"] == 1
    assert "Strategic report" not in llm.calls[0][1]


def test_group_subsidiary_list_is_rechecked_by_the_same_rule(con, settings, tmp_path):
    # строка списка дочерних компаний владельца не называет: перепроверка, как и сбор, берёт его из записи файла —
    # иначе «Coca-Cola HBC Group» из ответа LLM опровергала бы звено к Coca-Cola HBC AG
    ao, url, row = "ru:7810249327", "https://data.fca.org.uk/artefacts/NSM/report.zip", "Multon AO Russia 50.0% 50.0%"
    report = esef_package("The following are the principal subsidiaries of the Group:", row)
    answer = {"relation": "owner", "object_name": "Coca-Cola HBC Group", "object_type": "company",
              "object_country": "CH", "share": 50, "quote": row}
    store.upsert_org(con, store.Org(id=ao, name='АО "МУЛТОН"', name_en='JSC "MULTON"', kind="ru", inn="7810249327"))
    store.add_claim(con, subject=f"org:{ao}", relation="chain_end", obj="end:ao_not_disclosed", method="parser",
                    source_id=store.add_source(con, url="https://egrul.nalog.ru/#inn=7810249327", kind="registry",
                                               publisher="egrul", content=b"x"))
    pages = write_pages(settings, OwnerPage(ao, url, "company_report", None, "",
                                            subsidiary_of=("Coca-Cola HBC AG", "CH")))
    gaps.run(con, mock_http(tmp_path / "gaps", {url: (200, report, "application/zip")}), FakeLlm(claims=[answer]),
             settings, pages)
    queue(con, f"org:{ao}|owner|org:nm:CH:cocacolahbcag")
    http = mock_http(tmp_path / "now", {url: (200, report, "application/zip")})
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[answer])))["confirmed"] == 1


def test_own_site_page_is_rechecked_by_the_same_rule(con, settings, tmp_path):
    # сайт самого юрлица: «Компания входит в группу …» без названия юрлица — подтверждает, а не «нет названия»
    store.upsert_org(con, store.Org(id="ru:5000000004", name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"))
    store.upsert_org(con, store.Org(id="ru:7701215046", name='ООО "МУЛТОН ПАРТНЕРС"', kind="ru", inn="7701215046"))
    url, quote = "https://www.zakrytoe.example/o-kompanii/", "Компания входит в группу Мултон Партнерс"
    sid = store.add_source(con, url=url, kind="company_report", publisher="zakrytoe.example", content=b"x")
    store.add_claim(con, subject="org:ru:5000000004", relation="owner", obj=MULTON, source_id=sid, method="llm",
                    quote="q")
    queue(con, f"org:ru:5000000004|owner|{MULTON}")
    answer = {"relation": "owner", "object_name": "Мултон Партнерс", "object_type": "company", "object_country": "RU",
              "quote": quote}
    http = mock_http(tmp_path, {url: (200, html("О компании. " + quote + "."), HTML)})
    write_pages(settings, OwnerPage("ru:5000000004", url, "company_report", None, "", own_site=True))
    assert recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[answer])))["confirmed"] == 1


def test_own_site_stub_without_the_name_does_not_refute(con, settings, tmp_path):
    # заглушка с кодом 200 на своём сайте (проверка браузера, стена cookie): подтвердить нечем, но и опровергать
    # звено по странице, где нет даже названия юрлица, нельзя
    store.upsert_org(con, store.Org(id="ru:5000000004", name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"))
    store.upsert_org(con, store.Org(id="ru:7701215046", name='ООО "МУЛТОН ПАРТНЕРС"', kind="ru", inn="7701215046"))
    url = "https://www.zakrytoe.example/o-kompanii/"
    sid = store.add_source(con, url=url, kind="company_report", publisher="zakrytoe.example", content=b"x")
    store.add_claim(con, subject="org:ru:5000000004", relation="owner", obj=MULTON, source_id=sid, method="llm",
                    quote="q")
    queue(con, f"org:ru:5000000004|owner|{MULTON}")
    http = mock_http(tmp_path, {url: (200, html("Checking your browser before accessing the site."), HTML)})
    write_pages(settings, OwnerPage("ru:5000000004", url, "company_report", None, "", own_site=True))
    counts = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[])))
    assert counts["refuted"] == 0 and counts["unavailable"] == 1


def test_trademark_page_claims_are_not_rechecked(con, settings):
    # поиск знаков в вебе удалён: утверждения uses_trademark прошлых сборок не перепроверяются (и не снимаются)
    claim = {"relation": "uses_trademark", "source_kind": "press", "publisher": "news.example"}
    assert recheck.check_claim(con, claim, ctx(settings)) == (recheck.UNAVAILABLE,
                                                              "для такого источника перепроверка не предусмотрена")


def test_missing_trademark_registry_row_does_not_refute_holder(con, settings):
    claim = {"relation": "holder", "source_kind": "registry", "publisher": "rospatent",
             "subject": "tm:999999", "object": MULTON}
    result, detail = recheck.check_claim(con, claim, ctx(settings))
    assert result == recheck.UNAVAILABLE and "нет в загруженном реестре" in detail


def test_recheck_loads_owner_page_config_once_per_context(con, settings, monkeypatch):
    from brands import owner_pages

    claim = {"subject": AG, "source_id": store.add_source(
        con, url=NEWS[0], kind="press", publisher="news-one.example", content=b"page")}
    page = OwnerPage(AG[4:], NEWS[0], "press", None, "")
    calls = []
    monkeypatch.setattr(owner_pages, "load", lambda path: calls.append(path) or [page])
    context = ctx(settings)
    assert recheck._owner_page(con, claim, context) == page
    assert recheck._owner_page(con, claim, context) == page
    assert calls == [settings.owner_pages_path]


def test_unexpected_error_marks_link_unavailable_and_queue_moves_on(con, settings, tmp_path):
    class Broken:
        def get(self, url, **kwargs):
            raise ValueError("ответ не JSON")

    press = press_listing(con, settings, tmp_path)
    registry = multon_with_old_owner(con, settings)
    queue(con, press, registry)
    counts = recheck.run(con, ctx(settings, http=Broken()))
    assert counts["edges"] == 2 and counts["unavailable"] == 2  # реестровое: ИНН не найден у FakeEgrul
    assert con.execute("SELECT count(*) FROM recheck WHERE done_at IS NULL").fetchone()[0] == 0
    details = [r[0] for r in con.execute("SELECT detail FROM claim_check WHERE result = 'unavailable'")]
    assert any("ValueError" in d for d in details)


def sady_on_shelf(con, settings, tmp_path) -> None:
    """Полка «Магнита» и производитель «Мой», подтверждённый реестром деклараций: утверждения с карточки и из реестра."""
    shelf.run(con, mock_http(tmp_path / "a", magnit_routes()), magnit_catalog(settings))
    declare_pair(con, "moy", "ООО «Сады Придонья»", "3400000011")
    manufacturers.run(con, FakeEgrul(companies={"3400000011": egrul_text(
        "3400000011", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "САДЫ ПРИДОНЬЯ"', 'АО "САДЫ ПРИДОНЬЯ"')}), settings)


def test_retailer_link_refuted_when_label_names_another_maker(con, settings, tmp_path):
    sady_on_shelf(con, settings, tmp_path)
    key = "brand:moy|manufacturer|org:ru:3400000011"
    assert key in published(con, settings)
    queue(con, key)
    changed = magnit_routes({"/product/1-moy": dict(sku="1", name="Нектар Мой", brand="Мой",
                                                    manufacturer="ООО «Другой завод»")})
    # карточка называет другого производителя: пары «Мой + Сады Придонья» на полке нет — и утверждение из реестра
    # больше не держится
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "b", changed)))["refuted"] == 1
    assert checks(con) == ["refuted", "refuted"]
    assert key not in published(con, settings)
    assert con.execute("SELECT status FROM manufacturer_name WHERE name_norm = 'другой завод'").fetchone()[0] == "pending"


def test_retailer_link_confirmed_when_label_is_unchanged(con, settings, tmp_path):
    sady_on_shelf(con, settings, tmp_path)
    key = "brand:moy|manufacturer|org:ru:3400000011"
    queue(con, key)
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "b", magnit_routes())))["confirmed"] == 1
    assert checks(con) == ["confirmed", "confirmed"] and key in published(con, settings)  # карточка и реестр


def test_recheck_of_a_card_is_not_a_shelf_observation(con, settings, tmp_path):
    """Перепроверка открывает карточку по адресу, а не находит её в разделе каталога: на полке она товар не видела.
    Дата наблюдения остаётся прежней — иначе одна жалоба сдвигала бы срок свежести всей полки
    (export.SHELF_FRESH_DAYS), а после сорванного обхода оставила бы в долях один перепроверенный товар."""
    import datetime as dt

    sady_on_shelf(con, settings, tmp_path)
    seen =[tuple(r) for r in con.execute("SELECT sku, observed_at FROM shelf_item ORDER BY sku")]
    queue(con, "brand:moy|manufacturer|org:ru:3400000011")
    clock.set_now(clock.now() + dt.timedelta(days=50))
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "b", magnit_routes())))["confirmed"] == 1
    assert [tuple(r) for r in con.execute("SELECT sku, observed_at FROM shelf_item ORDER BY sku")] == seen


def test_registry_manufacturer_claim_is_rechecked_by_the_pair(con, settings):
    brand = shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    upsert_ru_org(con, "5045016560")
    declare_pair(con, brand, "Марс", "5045016560", org_id="ru:5045016560")
    sid = con.execute("SELECT source_id FROM maker_check").fetchone()[0]
    store.add_claim(con, subject="brand:snickers", relation="manufacturer", obj="org:ru:5045016560", source_id=sid,
                    method="parser", quote="ЕАЭС N RU Д-TEST")
    claim = next(c for c in resolve.load_claims(con) if c["publisher"] == "fsa.gov.ru")
    assert recheck.check_claim(con, claim, ctx=None)[0] == recheck.CONFIRMED
    con.execute("UPDATE maker_check SET outcome = 'removed', org_id = NULL")
    assert recheck.check_claim(con, claim, ctx=None)[0] == recheck.REFUTED


@pytest.mark.parametrize("holder_inn, result", [("7800000009", "refuted"), ("7701215046", "confirmed")])
def test_trademark_holder_checked_against_registry(con, settings, holder_inn, result):
    store.upsert_org(con, store.Org(id="ru:7701215046", name="М", kind="ru", inn="7701215046"))
    con.execute("INSERT INTO tm_registry(reg_no, actual, card_url, dataset_version, holder_inn) "
                "VALUES ('999001', 1, 'https://www1.fips.ru/x', 'v2', ?)", (holder_inn,))
    sid = store.add_source(con, url="https://rospatent.gov.ru/x", kind="registry", publisher="rospatent", content=b"v1")
    store.add_claim(con, subject="tm:999001", relation="holder", obj=MULTON, source_id=sid, method="parser")
    queue(con, f"tm:999001|holder|{MULTON}")
    assert recheck.run(con, ctx(settings))[result] == 1 and checks(con) == [result]


BV_ID, AG_GLEIF = "org:xx:NL:58229906", "org:xx:CH:CHE-000.000.001"


class SnapshotGleif(FakeGleif):
    """Свежий ответ GLEIF о родителе — с другим содержимым, чем при сборе (новый снимок источника)."""

    def parent(self, lei):
        parent, _, url = super().parent(lei)
        return parent, b'{"snapshot": 2}', url


def gleif_parent(con, settings) -> str:
    """Coca-Cola HBC Holdings B.V. → Coca-Cola HBC AG по GLEIF (шаг foreign)."""
    store.upsert_org(con, store.Org(id=BV_ID[4:], name="КОКА-КОЛА ЭЙЧБИСИ ХОЛДИНГС Б.В.", kind="foreign",
                                    country="NL", reg_no="58229906"))
    foreign.run(con, FakeGleif(records={("58229906", "NL"): GLEIF_BV_RECORD},
                               parents={LEI_BV: Parent(GLEIF_AG_RECORD, None)}), settings)
    key = f"{BV_ID}|owner|{AG_GLEIF}"
    queue(con, key)
    return key


def test_gleif_link_confirmed_when_parent_is_the_same(con, settings, sent):
    key = gleif_parent(con, settings)
    gleif = SnapshotGleif(parents={LEI_BV: Parent(GLEIF_AG_RECORD, None)})
    assert recheck.run(con, ctx(settings, gleif=gleif))["confirmed"] == 1
    assert checks(con) == ["confirmed"] and key in published(con, settings) and sent == []


def test_gleif_link_refuted_when_parent_is_gone(con, settings, sent):
    key = gleif_parent(con, settings)
    assert key in published(con, settings)
    gleif = SnapshotGleif(parents={LEI_BV: Parent(None, "NON_CONSOLIDATING")})
    assert recheck.run(con, ctx(settings, gleif=gleif))["refuted"] == 1
    assert checks(con) == ["refuted"] and key not in published(con, settings) and len(sent) == 1


def test_recheck_max_per_run(con, settings):
    key = multon_with_old_owner(con, settings)
    queue(con, key, "org:ru:1|owner|org:ru:2", "org:ru:3|owner|org:ru:4")
    counts = recheck.run(con, ctx(dataclasses.replace(settings, recheck_max=2)))
    assert counts["edges"] == 2
    assert con.execute("SELECT COUNT(*) FROM recheck WHERE done_at IS NULL").fetchone()[0] == 1


def test_edge_without_current_claims_is_unavailable(con, settings, sent):
    queue(con, "org:ru:1|owner|org:ru:2")
    assert recheck.run(con, ctx(settings))["unavailable"] == 1 and checks(con) == [] and sent == []


GIRBO_URL = "https://bo.nalog.gov.ru/download/clarification/77"
GIRBO_PDF = b"%PDF-1.4 notes"
GIRBO_QUOTE = "акционером Общества является АО «Нарт Инвест» (ИНН 0901000006) с долей владения 100%"
GIRBO_ANSWER = {"role": "direct", "object_type": "company", "object_name": "АО «Нарт Инвест»", "object_country": "RU",
                "object_inn": "0901000006", "share": 100, "quote": GIRBO_QUOTE}
BENEFICIARIES = "Бенефициарными владельцами Общества являются граждане Российской Федерации"


def girbo_claims(con, monkeypatch, text: str) -> int:
    """АО «Закрытое» с утверждениями из пояснений ГИР БО; текст документа подменяет pypdf и Tesseract."""
    monkeypatch.setattr(ocr, "page_texts", lambda pdf, **kwargs: ([text], 0))
    store.upsert_org(con, store.Org(id="ru:5000000004", name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000004"))
    store.upsert_org(con, store.Org(id="ru:0901000006", name='АО "НАРТ ИНВЕСТ"', kind="ru", inn="0901000006"))
    return store.add_source(con, url=GIRBO_URL, kind="company_report", publisher="bo.nalog.gov.ru",
                            content=GIRBO_PDF, published_at="2025-12-31")


def girbo_owner(con, monkeypatch, text="1.6. Состав акционеров. " + GIRBO_QUOTE + ".") -> str:
    sid = girbo_claims(con, monkeypatch, text)
    store.add_claim(con, subject="org:ru:5000000004", relation="owner", obj="org:ru:0901000006", source_id=sid,
                    method="llm", quote="sha256:q", share_exact=100.0)
    key = "org:ru:5000000004|owner|org:ru:0901000006"
    queue(con, key)
    return key


def test_girbo_owner_confirmed_by_the_same_notes(con, settings, monkeypatch):
    girbo_owner(con, monkeypatch)
    notes = FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF})
    assert recheck.run(con, ctx(settings, girbo=notes, llm=FakeLlm(holders=[GIRBO_ANSWER])))["confirmed"] == 1
    assert notes.downloads == [GIRBO_URL]


def test_girbo_recheck_refutes_a_previous_year_shareholder(con, settings, monkeypatch):
    key = girbo_owner(con, monkeypatch, text="Состав акционеров по состоянию на 31.12.2024. " + GIRBO_QUOTE)
    claim = recheck._edge_claims(con, key)[0]
    result, _ = recheck.check_claim(con, claim, ctx(
        settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}), llm=FakeLlm(holders=[GIRBO_ANSWER])))
    assert result == recheck.REFUTED


def test_girbo_owner_refuted_when_notes_name_another(con, settings, monkeypatch, sent):
    other = "акционером Общества является АО «Сосед» (ИНН 0902000009) с долей владения 100%"
    key = girbo_owner(con, monkeypatch, text="Состав акционеров. " + other + ".")
    answer = {**GIRBO_ANSWER, "object_name": "АО «Сосед»", "object_inn": "0902000009", "quote": other}
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}),
                                  llm=FakeLlm(holders=[answer])))
    assert counts["refuted"] == 1 and key not in published(con, settings)


def test_girbo_owner_refuted_when_the_company_is_only_the_ultimate_parent(con, settings, monkeypatch):
    # при сборе компанию с ролью «конечный контроль» над АО не ставят: жалоба «это не прямой владелец» снимает звено
    key = girbo_owner(con, monkeypatch)
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}),
                                  llm=FakeLlm(holders=[{**GIRBO_ANSWER, "role": "ultimate"}])))
    assert counts["refuted"] == 1 and key not in published(con, settings)


def test_girbo_persons_end_refuted_when_notes_name_a_direct_company(con, settings, monkeypatch):
    # бенефициар-физлицо рядом с прямым акционером-компанией конца «физлица» при сборе не даёт — и не подтверждает
    sid = girbo_claims(con, monkeypatch, GIRBO_QUOTE + ". " + BENEFICIARIES + ".")
    store.add_claim(con, subject="org:ru:5000000004", relation="chain_end", obj="end:persons", source_id=sid,
                    method="llm", quote="sha256:p")
    queue(con, "org:ru:5000000004|chain_end|end:persons")
    person = {"role": "ultimate", "object_type": "person", "object_name": "", "share": None, "quote": BENEFICIARIES}
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}),
                                  llm=FakeLlm(holders=[GIRBO_ANSWER, person])))
    assert counts["refuted"] == 1


def test_girbo_text_without_owner_words_is_unavailable(con, settings, monkeypatch):
    # документ тот же, а слов о владельцах в тексте нет — значит, не прочитался текст (сбой распознавания)
    key = girbo_owner(con, monkeypatch, text="Основные средства и запасы за 2025 год.")
    llm = FakeLlm(holders=[GIRBO_ANSWER])
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}), llm=llm))
    assert counts["unavailable"] == 1 and llm.calls == [] and key in published(con, settings)


def test_girbo_notes_unavailable_keep_the_link(con, settings, monkeypatch):
    key = girbo_owner(con, monkeypatch)
    assert recheck.run(con, ctx(settings, girbo=FakeGirbo()))["unavailable"] == 1  # PDF не скачался
    assert key in published(con, settings)


def test_girbo_persons_end_confirmed(con, settings, monkeypatch):
    sid = girbo_claims(con, monkeypatch, BENEFICIARIES + ".")
    store.add_claim(con, subject="org:ru:5000000004", relation="chain_end", obj="end:persons", source_id=sid,
                    method="llm", quote="sha256:p")
    queue(con, "org:ru:5000000004|chain_end|end:persons")
    answer = {"role": "ultimate", "object_type": "person", "object_name": "", "share": None, "quote": BENEFICIARIES}
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}),
                                  llm=FakeLlm(holders=[answer])))
    assert counts["confirmed"] == 1


GIRBO_QUOTE_20 = GIRBO_QUOTE.replace("100%", "20%")
GIRBO_ANSWER_20 = {**GIRBO_ANSWER, "share": 20, "quote": GIRBO_QUOTE_20}


def test_girbo_share_complaint_same_notes_only_refutes(con, settings, monkeypatch):
    # жалоба на долю: акционер в пояснениях тот же, доля — 20%, а звено опубликовано со 100%. Документ прежний —
    # нового утверждения нет, а неподтверждённая доля не публикуется
    key = girbo_owner(con, monkeypatch, text="1.6. Состав акционеров. " + GIRBO_QUOTE_20 + ".")
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}),
                                  llm=FakeLlm(holders=[GIRBO_ANSWER_20])))
    assert counts["refuted"] == 1
    detail = con.execute("SELECT detail FROM claim_check").fetchone()[0]
    assert "доля в пояснениях ГИР БО — 20% вместо 100%" in detail and "прежний" in detail
    assert owner_claims(con, "org:ru:5000000004") == 1 and key not in published(con, settings)


def test_girbo_share_complaint_new_document_replaces_the_share(con, settings, monkeypatch):
    key = girbo_owner(con, monkeypatch, text="1.6. Состав акционеров. " + GIRBO_QUOTE_20 + ".")
    clock.set_now(clock.now() + dt.timedelta(days=1))
    counts = recheck.run(con, ctx(settings, girbo=FakeGirbo(pdfs={GIRBO_URL: b"%PDF-1.4 notes, v2"}),
                                  llm=FakeLlm(holders=[GIRBO_ANSWER_20])))
    assert counts["refuted"] == 1
    assert "записано утверждений: 1" in con.execute("SELECT detail FROM claim_check").fetchone()[0]
    assert con.execute("SELECT published_at FROM source WHERE url = ? ORDER BY id DESC",
                       (GIRBO_URL,)).fetchone()[0] == "2025-12-31"
    published(con, settings)
    assert published_share(con, key) == 20


@pytest.mark.parametrize("heading", ["По состоянию на 31.12.{} акционеры Общества",
                                     "Акционеры Общества с 01.01.2024 по 31.12.{}"])
@pytest.mark.parametrize("year, expected", [(2024, "refuted"), (2025, "confirmed")])
def test_girbo_recheck_table_header(con, settings, monkeypatch, heading, year, expected):
    row = "АО «Нарт Инвест» (ИНН 0901000006) 100%"
    key = girbo_owner(con, monkeypatch, text=heading.format(year) + " " + row)
    claim, = recheck._edge_claims(con, key)
    result, _ = recheck.check_claim(con, claim, ctx(
        settings, girbo=FakeGirbo(pdfs={GIRBO_URL: GIRBO_PDF}), llm=FakeLlm(holders=[dict(GIRBO_ANSWER, quote=row)])))
    assert result == expected


@pytest.mark.parametrize("extra,expected", [("", "refuted"), (bv_page(100), "unavailable")])
def test_explicit_mismatch_on_long_report(con, settings, tmp_path, extra, expected):
    bv_owner(con, settings, tmp_path, bv_page(100), 100)
    body = html(bv_page(20) + "." + "a" * (gaps.MAX_TEXT + 10) + " " + extra)
    http = mock_http(tmp_path / "long", {BV_URL: (200, body, HTML)})
    counts = recheck.run(con, ctx(settings, http=http, llm=FakeLlm(claims=[bv_answer(20, bv_page(20))])))
    assert counts[expected] == 1


def test_retailer_with_changed_slug_and_missing_brand_before_registry(con, settings, tmp_path, monkeypatch):
    sady_on_shelf(con, settings, tmp_path)
    queue(con, "brand:moy|manufacturer|org:ru:3400000011")
    con.execute("UPDATE shelf_item SET url='https://magnit.ru/product/1-renamed' WHERE sku='1'")
    original = recheck._edge_claims
    monkeypatch.setattr(recheck, "_edge_claims", lambda *args: sorted(original(*args), key=lambda c: c["source_kind"]))
    changed = magnit_routes({"/product/1-renamed": dict(sku="1", name="Нектар", brand="", manufacturer="Завод")})
    assert recheck.run(con, ctx(settings, http=mock_http(tmp_path / "new", changed)))["refuted"] == 1
    assert checks(con) == ["refuted", "refuted"]
    assert con.execute("SELECT manufacturer_norm FROM shelf_item WHERE sku='1'").fetchone()[0] is None
