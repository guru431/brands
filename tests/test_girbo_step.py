"""Шаг girbo: отбор АО, годность отчёта, повторное чтение, сбои источника, утечки (спецификация 2Б, 3–5, 7)."""
import dataclasses
import datetime as dt

import pytest

from brands import cli, clock, db, ocr, resolve, store
from brands.llm import MAX_TEXT, LlmBadOutput, LlmError
from brands.persons import find_leaks
from brands.sources.egrul import EgrulError, EgrulServiceError
from brands.sources.girbo import Report
from brands.steps import girbo, manufacturers
from fakes import FakeEgrul, FakeGirbo, FakeLlm
from samples import OOO_SISTEMA, PAO_SISTEMA, PERSON_STRINGS

AO, INN, GID = "ru:5000000004", "5000000004", 501
REPORT = Report(2025, 77, True)
PDF = b"%PDF-1.4 notes 2025"
NOTES = ("Пояснения к бухгалтерской отчётности за 2025 год. 1.6. Состав акционеров общества. По состоянию на "
         "31.12.2025 акционером Общества является АО «Нарт Инвест» (ИНН 0901000006) с долей владения 100%. "
         "Генеральный директор — Петров Пётр Петрович, ИНН 500000000001.")
QUOTE = "акционером Общества является АО «Нарт Инвест» (ИНН 0901000006) с долей владения 100%"
NART = {"role": "direct", "object_type": "company", "object_name": "АО «Нарт Инвест»", "object_country": "RU",
        "object_inn": "0901000006", "share": 100, "quote": QUOTE}


@pytest.fixture
def texts(monkeypatch):
    """Текст документа по байтам PDF вместо pypdf и Tesseract; исключение в словаре — бросается."""
    pages: dict[bytes, object] = {PDF: NOTES}

    def page_texts(pdf, *, max_pages, workers, run=None):
        value = pages[pdf]
        if isinstance(value, Exception):
            raise value
        return [value], 1

    monkeypatch.setattr(ocr, "page_texts", page_texts)
    return pages


def closed_ao(con, inn=INN) -> str:
    org_id = store.ru_org_id(inn)
    store.upsert_org(con, store.Org(id=org_id, name='АО "ЗАКРЫТОЕ"', kind="ru", inn=inn))
    sid = store.add_source(con, url=f"https://egrul.nalog.ru/#inn={inn}", kind="registry", publisher="egrul",
                           content=inn.encode())
    store.add_claim(con, subject=f"org:{org_id}", relation="chain_end", obj="end:ao_not_disclosed", source_id=sid,
                    method="parser")
    return org_id


def fake(**kw) -> FakeGirbo:
    base = dict(orgs={INN: GID}, reports={GID: REPORT}, pdfs={REPORT.notes_url: PDF})
    return FakeGirbo(**{**base, **kw})


def test_previous_year_shareholders_do_not_mix_with_the_report_date(con, settings, texts):
    closed_ao(con)
    former_quote = "АО «Сосед» (ИНН 0902000009) 85%"
    former_person = "Физические лица — акционеры Общества 15%"
    texts[PDF] = ("Акционером Общества по состоянию на 31.12.2025 является: " + QUOTE + ". "
                  "Акционерами Общества по состоянию на 31.12.2024 являлись: "
                  + former_quote + ". " + former_person + ".")
    former = {**NART, "object_name": "АО «Сосед»", "object_inn": "0902000009",
              "share": 85, "quote": former_quote}
    person = {**NART, "object_type": "person", "object_name": "", "object_inn": None,
              "share": 15, "quote": former_person}
    counts = girbo.run(con, fake(), FakeLlm(holders=[NART, former, person]), settings)
    assert counts["rejected"] == 2
    assert [tuple(r) for r in con.execute("SELECT object, share_exact FROM claim WHERE method = 'llm'")] == [
        ("org:ru:0901000006", 100.0)]


@pytest.mark.parametrize("start, end, rejected", [
    ("27 12.2024", "26.08.2025", True),
    ("27 12.2024", "31.12.2025", False),
    ("01.01.2026", "31.12.2026", True),
])
def test_explicit_ownership_period_is_checked_at_the_report_date(con, settings, texts, start, end, rejected):
    closed_ao(con)
    quote = (f"АО «Нарт Инвест» (ИНН 0901000006) с {start} г. по {end} г. "
             "являлось акционером Общества, владевшим 100% акций")
    texts[PDF] = "Связанные стороны. " + quote + "."
    counts = girbo.run(con, fake(), FakeLlm(holders=[{**NART, "quote": quote}]), settings)
    assert counts["rejected"] == int(rejected)
    assert counts["claims"] == int(not rejected)


def checked(con, org_id=AO):
    row = con.execute("SELECT checked_at, period, outcome FROM girbo_check WHERE org_id = ?", (org_id,)).fetchone()
    return tuple(row) if row else None


def test_notes_close_the_chain_with_a_company_report_claim(con, settings, texts):
    closed_ao(con)
    counts = girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    assert counts["claims"] == 1 and counts["documents"] == 1 and counts["ocr_pages"] == 1
    row = con.execute("SELECT c.object, c.share_exact, c.quote, s.kind, s.publisher, s.url, s.published_at "
                      "FROM claim c JOIN source s ON s.id = c.source_id WHERE c.method = 'llm'").fetchone()
    assert (row["object"], row["share_exact"]) == ("org:ru:0901000006", 100.0) and row["quote"].startswith("sha256:")
    assert (row["kind"], row["publisher"], row["url"], row["published_at"]) == (
        "company_report", "bo.nalog.gov.ru", REPORT.notes_url, "2025-12-31")
    assert checked(con) == ("2026-10-08T12:00:00+00:00", "2025", "claims")


def test_same_period_is_not_downloaded_again(con, settings, texts):
    closed_ao(con)
    girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    clock.set_now(clock.now() + dt.timedelta(days=31))
    again = fake()
    counts = girbo.run(con, again, FakeLlm(holders=[NART]), settings)
    assert counts["unchanged"] == 1 and again.downloads == []
    assert checked(con) == (clock.now_iso(), "2025", "claims")  # прежний итог остаётся


def test_recently_checked_org_waits(con, settings, texts):
    closed_ao(con)
    girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["orgs"] == 0


@pytest.mark.parametrize("kw, outcome", [
    (dict(orgs={}), "not_found"),
    (dict(reports={}), "no_notes"),
    (dict(reports={GID: Report(2023, 77, True)}), "stale"),
    (dict(reports={GID: Report(2025, 77, False)}), "no_notes"),
])
def test_nothing_to_read_is_counted_and_marked(con, settings, texts, kw, outcome):
    closed_ao(con)
    source, llm = fake(**kw), FakeLlm(holders=[NART])
    counts = girbo.run(con, source, llm, settings)
    assert counts[outcome] == 1 and counts["claims"] == 0 and source.downloads == [] and llm.calls == []
    assert checked(con)[2] == outcome


GLUED = {**NART, "quote": "акционером Общества является ... с долей владения 100%"}  # склейка через «…»: не дословно


def test_glued_quote_is_asked_again(con, settings, texts):
    # первый проход 2026-10-15: LLM склеивала строку таблицы через «…», и верные записи отвергались проверкой цитаты
    closed_ao(con)
    answers = [[GLUED], [NART]]
    llm = FakeLlm(holders=lambda user: answers.pop(0))
    assert girbo.run(con, fake(), llm, settings)["claims"] == 1 and len(llm.calls) == 2
    assert checked(con)[2] == "claims"


def test_rejected_answer_is_asked_at_most_attempts_times(con, settings, texts):
    closed_ao(con)
    llm = FakeLlm(holders=[GLUED])
    counts = girbo.run(con, fake(), llm, settings)
    assert counts["claims"] == 0 and counts["rejected"] == 1 and len(llm.calls) == girbo.ATTEMPTS
    assert checked(con)[2] == "rejected"


def test_no_owner_words_means_no_llm_call(con, settings, texts):
    closed_ao(con)
    texts[PDF] = "Пояснения к бухгалтерской отчётности. Основные средства и запасы за 2025 год."
    llm = FakeLlm(holders=[NART])
    assert girbo.run(con, fake(), llm, settings)["no_mentions"] == 1 and llm.calls == []
    assert checked(con)[1:] == ("2025", "no_mentions")


def test_too_long_document_is_counted_and_marked(con, settings, texts):
    closed_ao(con)
    texts[PDF] = ocr.TooLong("120 стр. при пределе 80")
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["too_long"] == 1
    assert checked(con)[1:] == ("2025", "too_long")


@pytest.mark.parametrize("breaks", ["source", "pdf", "ocr", "llm"])
def test_failures_are_errors_and_org_is_retried(con, settings, texts, breaks):
    # нечитаемый документ — не ошибка источника: errors ведёт проблему «источник неделю отдаёт ошибки», а обрезанный
    # в ГИР БО PDF держал её две недели подряд (2026-10-25)
    closed_ao(con)
    source = fake(fail={INN}) if breaks == "source" else fake(pdfs={}) if breaks == "pdf" else fake()
    if breaks == "ocr":
        texts[PDF] = ocr.OcrError("страница 3: TimeoutExpired")

    def down(user):
        raise LlmError("шлюз ответил HTTP 502")

    counts = girbo.run(con, source, FakeLlm(holders=down if breaks == "llm" else [NART]), settings)
    assert (counts["errors"], counts["unreadable"]) == ((0, 1) if breaks == "ocr" else (1, 0))
    assert counts["claims"] == 0 and checked(con) == (None, None, None)


def test_egrul_failure_is_an_error_and_org_is_retried(con, settings, texts):
    # сбой ЕГРЮЛ при поиске акционера: источник не пишется, АО не отмечается — иначе оно закрылось бы на год
    closed_ao(con)

    def down(name):
        raise EgrulError("egrul.nalog.ru: HTTP 502")

    counts = girbo.run(con, fake(), FakeLlm(holders=[{**NART, "object_inn": None}]), settings, resolve_ru=down)
    assert counts["errors"] == 1 and counts["unresolved"] == 0 and checked(con) == (None, None, None)
    assert con.execute("SELECT COUNT(*) FROM source WHERE publisher = 'bo.nalog.gov.ru'").fetchone()[0] == 0


def test_egrul_outage_never_postpones_the_company(con, settings, texts):
    closed_ao(con)

    def offline(name):
        raise EgrulServiceError("HTTP 502")

    for _ in range(girbo.MAX_FAILURES):
        counts = girbo.run(con, fake(), FakeLlm(holders=[{**NART, "object_inn": None}]), settings, resolve_ru=offline)
        assert counts["errors"] == 1 and not counts["failed"]
    assert checked(con) is None
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["claims"] == 1


def test_repeated_failure_is_named_in_the_log_and_postponed(con, settings, texts, capsys):
    # нечитаемый документ: причина — в журнале и в girbo_check; после MAX_FAILURES сбоев подряд АО откладывается,
    # а не распознаётся каждое воскресенье и не держит алерт «источник недоступен»
    closed_ao(con)
    texts[PDF] = ocr.OcrError("страница 3: TimeoutExpired")
    for attempt in range(1, girbo.MAX_FAILURES + 1):
        counts = girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
        gave_up = attempt == girbo.MAX_FAILURES
        assert (counts["unreadable"], counts["failed"], counts["errors"]) == ((0, 1, 0) if gave_up else (1, 0, 0))
        clock.set_now(clock.now() + dt.timedelta(days=7))
    assert f"girbo: {AO}: OcrError: страница 3: TimeoutExpired" in capsys.readouterr().err
    row = con.execute("SELECT outcome, failures, error FROM girbo_check").fetchone()
    assert tuple(row) == ("failed", girbo.MAX_FAILURES, "OcrError: страница 3: TimeoutExpired")
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["orgs"] == 0  # ждёт recheck_days


def test_success_ends_the_series_of_failures(con, settings, texts):
    closed_ao(con)
    texts[PDF] = ocr.OcrError("страница 3: TimeoutExpired")
    girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    texts[PDF] = NOTES
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["claims"] == 1
    assert tuple(con.execute("SELECT outcome, failures, error FROM girbo_check").fetchone()) == ("claims", 0, None)


def test_llm_error_text_stays_out_of_the_log(con, settings, texts, capsys):
    # в сообщении шлюза бывает ответ модели, а в нём — имена людей из пояснений: в журнал идёт только класс ошибки
    closed_ao(con)

    def chatty(user):
        raise LlmError("шлюз ответил HTTP 500: 'Владелец — Петров Пётр Петрович'")

    girbo.run(con, fake(), FakeLlm(holders=chatty), settings)
    assert "Петров" not in capsys.readouterr().err
    assert con.execute("SELECT error FROM girbo_check").fetchone()[0] == "LlmError"


def test_bad_llm_output_is_read_again_after_the_pause(con, settings, texts):
    # ответ не по схеме (в том числе обрезанный по max_tokens): отчёт не считается прочитанным на год вперёд
    closed_ao(con)

    def odd(user):
        raise LlmBadOutput("в ответе нет JSON-объекта")

    assert girbo.run(con, fake(), FakeLlm(holders=odd), settings)["bad_output"] == 1
    assert checked(con)[1:] == (None, "bad_output")
    clock.set_now(clock.now() + dt.timedelta(days=31))
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["claims"] == 1


def test_later_correction_of_the_same_period_is_read(con, settings, texts):
    # к годовому отчёту без пояснений позже подана корректировка с пояснениями: период тот же, документ новый
    closed_ao(con)
    assert girbo.run(con, fake(reports={GID: Report(2025, 76, False)}), FakeLlm(), settings)["no_notes"] == 1
    clock.set_now(clock.now() + dt.timedelta(days=31))
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)["claims"] == 1
    row = con.execute("SELECT period, correction_id, outcome FROM girbo_check").fetchone()
    assert tuple(row) == ("2025", "77", "claims")


def test_fragments_over_the_llm_limit_are_counted(con, settings, texts):
    # LLM читает не больше MAX_PARTS частей: «владельцев нет» из-за обрезки должно отличаться от настоящего
    closed_ao(con)
    texts[PDF] = " ".join(f"акционер {i} " + "y" * 3000 for i in range(20))
    llm = FakeLlm(holders=[])
    counts = girbo.run(con, fake(), llm, settings)
    assert counts["truncated"] == 1 and counts["no_holders"] == 1
    assert len(llm.calls) == girbo.MAX_PARTS and all(len(user) < MAX_TEXT + 200 for _, user in llm.calls)


def test_owner_named_past_the_first_part_is_read(con, settings, texts):
    # АО «Система Финанс», 2025: «акционер» есть уже в учётной политике, а единственный акционер назван в конце
    # документа — за первыми MAX_TEXT символами фрагментов; при чтении одной частью итог был no_holders
    closed_ao(con)
    texts[PDF] = " ".join(f"акционер {i} " + "y" * 3000 for i in range(8)) + " " + NOTES
    llm = FakeLlm(holders=lambda user: [NART] if QUOTE in user else [])
    counts = girbo.run(con, fake(), llm, settings)
    assert counts["claims"] == 1 and counts["truncated"] == 0 and len(llm.calls) == 2


def test_person_called_a_company_reaches_neither_the_database_nor_the_registry(con, settings, texts):
    # правило проекта: физлиц нет нигде — ни в org.name, ни в поисковом запросе к egrul.nalog.ru
    closed_ao(con)
    quote = "акционерами Общества являются Петров Пётр Петрович и АО «Нарт Инвест» (ИНН 0901000006)"
    texts[PDF] = "Состав акционеров: " + quote + "."
    people = [{**NART, "object_name": "Петров Пётр Петрович", "object_country": country, "object_inn": inn, "quote": quote}
              for country in ("RU", None) for inn in ("0901000006", None)]
    asked = []
    counts = girbo.run(con, fake(), FakeLlm(holders=people), settings, resolve_ru=asked.append)
    assert counts["rejected"] == 4 and counts["claims"] == 0 and asked == []
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []
    assert con.execute("SELECT COUNT(*) FROM org").fetchone()[0] == 1


@pytest.mark.parametrize("answer, outcome", [
    ([], "no_holders"),
    ([{**NART, "quote": "акционером Общества является АО «Сосед» с долей владения 100%"}], "rejected"),
    ([{**NART, "object_inn": None}], "unwritten"),  # принято, но в ЕГРЮЛ не нашлось
])
def test_read_document_without_claims(con, settings, texts, answer, outcome):
    # источник пишется, только если принята хотя бы одна запись (спецификация, 4.4): у unwritten он есть, звеньев нет
    closed_ao(con)
    girbo.run(con, fake(), FakeLlm(holders=answer), settings, resolve_ru=lambda name: None)
    assert con.execute("SELECT COUNT(*) FROM source WHERE publisher = 'bo.nalog.gov.ru'").fetchone()[0] == (
        1 if outcome == "unwritten" else 0)
    assert con.execute("SELECT COUNT(*) FROM claim WHERE method = 'llm'").fetchone()[0] == 0
    assert checked(con)[1:] == ("2025", outcome)


def test_reread_document_with_its_links_in_the_base_is_claims(con, settings, texts):
    # после смены правил приёма строки girbo_check удаляются, и тот же документ читается снова: прежние звенья
    # находятся опять, add_claim их не дублирует — но звенья у документа есть, итог claims (приёмка 2Б, 2026-10-15)
    closed_ao(con)
    girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    con.execute("DELETE FROM girbo_check")
    counts = girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    assert counts["documents"] == 1 and counts["claims"] == 0
    assert checked(con)[2] == "claims"
    assert con.execute("SELECT COUNT(*) FROM claim_check").fetchone()[0] == 0


def test_llm_wording_never_becomes_an_org_name(con, settings, texts):
    # LLM сама приставила ОПФ к ФИО из цитаты: название нового юрлица — ИНН до выписки, текст модели в базу не идёт
    closed_ao(con)
    quote = "акционером Общества является Петров Пётр Петрович (ИНН 0901000006)"
    texts[PDF] = "Состав акционеров: " + quote + "."
    invented = {**NART, "object_name": "АО Петров Пётр Петрович", "quote": quote}
    assert girbo.run(con, fake(), FakeLlm(holders=[invented]), settings)["claims"] == 1
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []


NEW_PDF = b"%PDF-1.4 notes 2025, another shareholder"
OTHER = "акционером Общества является ООО «Игрек» с долей владения 100%"
OWNER_KEY = f"org:{AO}|owner|org:ru:0901000006"


def published(con, settings) -> set[str]:
    build_id = resolve.run(con, settings, accept_held=True).build_id
    return {e.key for e in resolve.load_build_edges(con, build_id)}


@pytest.mark.parametrize("answer, kept", [({**NART, "share": 20}, True), (NART, False)])
def test_reread_document_keeps_a_refuted_share(con, settings, texts, answer, kept):
    # перепроверка по жалобе опровергла долю 100%; строки girbo_check удалили, и тот же документ читается снова:
    # add_source сдвигает retrieved_at, но опровержение остаётся, если чтение не повторило ту же долю (20 в цитате
    # нет — доля не указана); повторило — опровержение снято
    closed_ao(con)
    girbo.run(con, fake(), FakeLlm(holders=[NART]), settings)
    claim_id = con.execute("SELECT id FROM claim WHERE relation = 'owner'").fetchone()[0]
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result, detail) VALUES (?, ?, 'refuted', 'жалоба')",
                (claim_id, clock.now_iso()))
    assert OWNER_KEY not in published(con, settings)
    con.execute("DELETE FROM girbo_check")
    clock.set_now(clock.now() + dt.timedelta(days=1))
    assert girbo.run(con, fake(), FakeLlm(holders=[answer]), settings)["documents"] == 1
    assert (OWNER_KEY in published(con, settings)) is not kept
    last = con.execute("SELECT detail FROM claim_check ORDER BY id DESC").fetchone()[0]
    assert (last == store.REREAD_DETAIL) is kept


def notes_of_2024_then_2025(con, settings, texts, answer) -> dict:
    """Пояснения за 2024 год назвали владельцем «Нарт Инвест»; через месяц появились пояснения за 2025 год."""
    closed_ao(con)
    old = Report(2024, 70, True)
    texts[PDF] = NOTES.replace("2025", "2024")
    girbo.run(con, fake(reports={GID: old}, pdfs={old.notes_url: PDF}), FakeLlm(holders=[NART]), settings)
    assert OWNER_KEY in published(con, settings)
    clock.set_now(clock.now() + dt.timedelta(days=31))
    texts[NEW_PDF] = "Состав акционеров. " + OTHER + "."
    return girbo.run(con, fake(pdfs={REPORT.notes_url: NEW_PDF}), FakeLlm(holders=[answer]), settings,
                     resolve_ru=lambda name: None)


def test_fresh_notes_naming_another_owner_retire_the_former_link(con, settings, texts):
    # свежие пояснения называют другого акционера, запись принята, но юрлицо в ЕГРЮЛ не нашлось: прежнее звено
    # больше не публикуется — АО возвращается к «акционеры не раскрываются»
    another = {**NART, "object_name": "ООО «Игрек»", "object_inn": None, "quote": OTHER}
    counts = notes_of_2024_then_2025(con, settings, texts, another)
    assert counts["unresolved"] == 1 and checked(con)[1:] == ("2025", "unwritten")
    edges = published(con, settings)
    assert OWNER_KEY not in edges and f"org:{AO}|chain_end|end:ao_not_disclosed" in edges


def test_fresh_notes_with_rejected_records_keep_the_former_link(con, settings, texts):
    # записи отвергнуты (цитаты нет в тексте) — свежий документ ничего не сказал: прежний снимок остаётся
    rejected = {**NART, "quote": "акционером Общества является АО «Сосед» с долей владения 100%"}
    counts = notes_of_2024_then_2025(con, settings, texts, rejected)
    assert counts["rejected"] == 1 and OWNER_KEY in published(con, settings)


def test_egrul_captcha_stops_and_rolls_back(con, settings, texts):
    closed_ao(con)
    egrul = FakeEgrul(limit_after=0)
    counts = girbo.run(con, fake(), FakeLlm(holders=[{**NART, "object_inn": None}]), settings,
                       resolve_ru=lambda name: manufacturers.exact_org(con, egrul, name))
    assert counts["stopped"] == 1 and checked(con) is None
    assert con.execute("SELECT COUNT(*) FROM source WHERE publisher = 'bo.nalog.gov.ru'").fetchone()[0] == 0


def test_owner_without_inn_is_found_by_the_quoted_legal_form(con, settings, texts):
    # АО «Система Финанс», 2025: ИНН акционера в пояснениях нет, а без ОПФ «афк система» — и ПАО, и действующее ООО
    closed_ao(con)
    quote = ("Единственным акционером Общества по состоянию на 31.12.2025 г. является ПАО АФК «Система», которому "
             "принадлежит 100% акций Общества")
    texts[PDF] = f"Пояснения за 2025 год. {quote}."
    holder = {**NART, "object_name": "ПАО АФК «Система»", "object_inn": None, "quote": quote}
    egrul = FakeEgrul(searches={"афк система": [{**PAO_SISTEMA, "tot": "2"}, OOO_SISTEMA],
                                "ПАО АФК «Система»": [{**PAO_SISTEMA, "tot": "1"}]})
    counts = girbo.run(con, fake(), FakeLlm(holders=[holder]), settings,
                       resolve_ru=lambda name: manufacturers.exact_org(con, egrul, name))
    assert counts["claims"] == 1 and checked(con)[2] == "claims"
    assert con.execute("SELECT object FROM claim WHERE relation = 'owner'").fetchone()[0] == "org:ru:7703104630"


def test_only_ao_ends_without_registry_owner_are_targets(con, settings):
    closed_ao(con)
    owned = closed_ao(con, "5000000005")
    sid = store.add_source(con, url="https://egrul.nalog.ru/#inn=5000000005", kind="registry", publisher="egrul",
                           content=b"owned")
    store.add_claim(con, subject=f"org:{owned}", relation="owner", obj="org:ru:0901000006", source_id=sid,
                    method="parser")
    store.upsert_org(con, store.Org(id="ru:5000000006", name="ООО", kind="ru", inn="5000000006"))
    store.add_claim(con, subject="org:ru:5000000006", relation="chain_end", obj="end:persons", source_id=sid,
                    method="parser")
    assert [o["id"] for o in girbo.target_orgs(con)] == [AO]


def test_owner_of_an_older_registry_snapshot_does_not_hide_the_target(con, settings):
    # старая выписка называла участника, новая — только «акционеры не раскрываются»
    sid = store.add_source(con, url=f"https://egrul.nalog.ru/#inn={INN}", kind="registry", publisher="egrul",
                           content=b"old")
    store.add_claim(con, subject=f"org:{AO}", relation="owner", obj="org:ru:0901000006", source_id=sid,
                    method="parser")
    clock.set_now(clock.now() + dt.timedelta(days=7))
    closed_ao(con)
    assert [o["id"] for o in girbo.target_orgs(con)] == [AO]


def test_refuted_registry_owner_does_not_hide_the_target(con, settings):
    closed_ao(con)
    sid = con.execute("SELECT source_id FROM claim").fetchone()[0]
    claim_id = store.add_claim(con, subject=f"org:{AO}", relation="owner", obj="org:ru:0901000006", source_id=sid,
                               method="parser")
    assert girbo.target_orgs(con) == []
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, ?, 'refuted')",
                (claim_id, clock.now_iso()))
    assert [o["id"] for o in girbo.target_orgs(con)] == [AO]


def test_max_orgs_per_run(con, settings, texts):
    closed_ao(con)
    closed_ao(con, "5000000005")
    small = dataclasses.replace(settings, girbo=dataclasses.replace(settings.girbo, max_orgs=1))
    assert girbo.run(con, fake(), FakeLlm(holders=[NART]), small)["orgs"] == 1


def test_notes_leave_no_copies_and_no_persons(con, settings, texts):
    closed_ao(con)
    director = {"role": "direct", "object_type": "person", "object_name": "Петров Пётр Петрович",
                "object_inn": "500000000001", "share": None,
                "quote": "Генеральный директор — Петров Пётр Петрович, ИНН 500000000001"}
    counts = girbo.run(con, fake(), FakeLlm(holders=[NART, director]), settings)
    assert counts["claims"] == 1 and counts["rejected"] == 1  # цитата о директоре — не о владельцах
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []
    assert not (settings.cache_dir / "copies").exists() and not (settings.cache_dir / "http").exists()


def test_weekly_cycle_reads_notes_first():
    assert cli.CYCLES["weekly"] == ("girbo", "gaps", "linkcheck")


def test_girbo_notes_command_hides_people(settings, texts, monkeypatch, capsys):
    director = {"role": "direct", "object_type": "person", "object_name": "Петров Пётр Петрович", "share": 40,
                "quote": "q" * 30}
    initials = {**NART, "object_name": "Балинов О.В.", "object_inn": None}
    monkeypatch.setattr(cli.Ctx, "girbo", property(lambda self: fake()))
    monkeypatch.setattr(cli.Ctx, "llm", property(lambda self: FakeLlm(holders=[NART, director, initials])))
    assert cli.main(["girbo-notes", INN]) == 0
    out = capsys.readouterr().out
    assert "период 2025 (годен), пояснения есть" in out and "АО «Нарт Инвест»" in out and "принято" in out
    assert "физлица" in out and "Петров" not in out and "Балинов" not in out and "500000000001" not in out


def test_girbo_notes_reports_only_the_type_of_invalid_output(settings, texts, monkeypatch, capsys):
    def invalid(user):
        raise LlmBadOutput("частный ответ")

    monkeypatch.setattr(cli.Ctx, "girbo", property(lambda self: fake()))
    monkeypatch.setattr(cli.Ctx, "llm", property(lambda self: FakeLlm(holders=invalid)))
    assert cli.main(["girbo-notes", INN]) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == f"{INN}: LLM: LlmBadOutput"
    assert not captured.out


def test_girbo_notes_command_gives_the_llm_the_subject_the_step_gives(con, settings, texts, monkeypatch, capsys):
    # шаг называет LLM субъект названием юрлица из базы: с «ИНН …» вывод команды мог бы не совпасть с шагом
    closed_ao(con)
    llm = FakeLlm(holders=[NART])
    monkeypatch.setattr(cli.Ctx, "girbo", property(lambda self: fake()))
    monkeypatch.setattr(cli.Ctx, "llm", property(lambda self: llm))
    assert cli.main(["girbo-notes", INN]) == 0
    assert llm.calls[0][1].startswith('Субъект: АО "ЗАКРЫТОЕ"\n')
