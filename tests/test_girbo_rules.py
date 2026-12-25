"""Шаг girbo, правила: фрагменты для LLM, приём записей, утверждения из пояснений (спецификация 2Б, 4.3, 5.2–5.3)."""
import pytest

from brands import db, store
from brands.llm import MAX_TEXT, Holder
from brands.persons import find_leaks
from brands.sources.egrul import EgrulError, EgrulLimit
from brands.steps import girbo

AO = "ru:5000000000"
TEXT = ("Пояснения к бухгалтерской отчётности АО «Закрытое» за 2025 год. 1.6. Состав акционеров общества. "
        "По состоянию на 31.12.2025 акционером Общества является АО «Нарт Инвест» (ИНН 0901000006) с долей "
        "владения 100%. Генеральный директор — Петров Пётр Петрович.")
QUOTE = "акционером Общества является АО «Нарт Инвест» (ИНН 0901000006) с долей владения 100%"


def holder(**kw) -> Holder:
    base = dict(role="direct", object_type="company", object_name="АО «Нарт Инвест»", object_country="RU",
                object_inn="0901000006", share=100.0, quote=QUOTE)
    return Holder(**{**base, **kw})


@pytest.mark.parametrize("dates", [("2024", "2025"), ("2025", "2024")])
def test_identical_quote_in_comparative_tables_keeps_the_current_occurrence(dates):
    text = " ".join(f"Акционер общества по состоянию на 31.12.{year}: {QUOTE}." for year in dates)
    assert girbo.accept(holder(), text, as_of="2025-12-31")


def person(share, quote=QUOTE, role="direct") -> Holder:
    return holder(role=role, object_type="person", object_name="", object_inn=None, share=share, quote=quote)


def ao(con):
    store.upsert_org(con, store.Org(id=AO, name='АО "ЗАКРЫТОЕ"', kind="ru", inn="5000000000"))


def source(con) -> int:
    return store.add_source(con, url="https://bo.nalog.gov.ru/download/clarification/77", kind="company_report",
                            publisher="bo.nalog.gov.ru", content=b"%PDF", published_at="2025-12-31")


def counts() -> dict[str, int]:
    return {"unresolved": 0, "ultimate_only": 0}


def rows(con):
    return sorted(tuple(r) for r in con.execute(
        "SELECT relation, object, share_exact FROM claim WHERE subject = ?", (f"org:{AO}",)))


def test_fragments_are_windows_around_owner_words():
    far = "x" * 5000
    text = far + " Состав акционеров общества. " + far + " Основное общество — ООО «Родитель». " + far
    part = girbo.fragments(text)
    assert "акционеров" in part and "Основное общество" in part and part.count("…") == 1
    assert len(part) < len(text) and girbo.fragments(far) == ""


def test_fragments_longer_than_the_llm_limit_are_not_cut_silently():
    # обрезает сам вызов LLM (MAX_TEXT): длинные фрагменты шаг читает частями (parts), лишние части считает truncated
    text = " ".join(f"акционер {i} " + "y" * 3000 for i in range(20))
    assert len(girbo.fragments(text)) > MAX_TEXT


def test_parts_keep_windows_whole_and_in_order():
    windows = [f"акционер {i} " + "y" * 7000 for i in range(5)]
    part = girbo.SEP.join(windows)
    chunks = girbo.parts(part)
    assert len(chunks) == 3 and all(len(c) <= MAX_TEXT for c in chunks)
    assert girbo.SEP.join(chunks) == part  # окна целиком, ничего не потеряно, порядок тот же
    assert [len(c) for c in girbo.parts("z" * (MAX_TEXT + 10))] == [MAX_TEXT, 10]  # окно длиннее части режется


def test_accept_needs_the_quote_in_the_full_text():
    assert girbo.accept(holder(), TEXT)
    assert not girbo.accept(holder(quote="акционером Общества является АО «Сосед» с долей владения 100%"), TEXT)


def test_company_must_be_named_in_the_quote():
    assert not girbo.accept(holder(object_name="ООО «Сосед»"), TEXT)


VBD_QUOTE = "Акционерами Общества являются ООО «Вимм-Билль-Данн Продукты Питания» 99,5944%"
VBD_TEXT = VBD_QUOTE + " и АО «Вимм-Билль-Данн Напитки» 0,4056%."


def test_one_shared_word_does_not_name_the_company():
    # название должно быть в цитате целиком: с чужим «ООО «Продукты Севера»» у цитаты общее только слово «Продукты»
    vbd = holder(object_name="ООО «Вимм-Билль-Данн Продукты Питания»", object_inn=None, quote=VBD_QUOTE)
    assert girbo.accept(vbd, VBD_TEXT)
    assert not girbo.accept(holder(object_name="ООО «Продукты Севера»", object_inn=None, quote=VBD_QUOTE), VBD_TEXT)


@pytest.mark.parametrize("country", ["RU", None])
@pytest.mark.parametrize("inn", ["0901000006", None])
def test_person_called_a_russian_company_is_rejected(country, inn):
    # LLM выдала человека за компанию (и приписала ему ИНН из той же цитаты): без ОПФ в названии это не юрлицо
    quote = "Акционерами Общества являются Петров Пётр Петрович и АО «Нарт Инвест» (ИНН 0901000006)"
    fake = holder(object_name="Петров Пётр Петрович", object_country=country, object_inn=inn, quote=quote)
    assert not girbo.accept(fake, quote + ".")


def test_initials_are_not_a_foreign_company():
    # ФИО с инициалами, которое LLM назвала иностранной компанией: признака юрлица нет — это может быть человек
    text = "Акционером Общества является Иванов Б.В. с долей 100%."
    initials = holder(object_name="Иванов Б.В.", object_country="NL", object_inn=None,
                      quote="Акционером Общества является Иванов Б.В. с долей 100%")
    assert not girbo.accept(initials, text)
    lotte_text = "Акционер Общества: «Лотте Хотэл Холдингс Юроуп Б.В.» Амстердам, Нидерланды 100%."
    lotte = holder(object_name="Лотте Хотэл Холдингс Юроуп Б.В.", object_country="NL", object_inn=None,
                   quote="Акционер Общества: «Лотте Хотэл Холдингс Юроуп Б.В.» Амстердам, Нидерланды 100%")
    assert girbo.accept(lotte, lotte_text)


def test_person_needs_only_the_quote():
    text = "Бенефициарными владельцами Общества являются граждане Российской Федерации."
    beneficiaries = person(None, "Бенефициарными владельцами Общества являются граждане Российской Федерации",
                           role="ultimate")
    assert girbo.accept(beneficiaries, text)


def test_quote_must_speak_about_owners():
    # директор, аудитор и регистратор — не владельцы: от ошибки роли защищала только подсказка LLM
    director = person(None, "Генеральный директор — Петров Пётр Петрович")
    auditor = holder(object_name="ООО «Аудит Плюс»", quote="Аудитор Общества — ООО «Аудит Плюс» (ИНН 0901000006)")
    registrar = holder(quote="Реестр акционеров Общества ведёт АО «Нарт Инвест» (ИНН 0901000006)")
    keeper = holder(quote="Держателем реестра акционеров Общества является АО «Нарт Инвест» (ИНН 0901000006)")
    for wrong in (director, auditor, registrar, keeper):
        assert not girbo.accept(wrong, wrong.quote + "."), wrong.quote


TABLE = ("Пояснения за 2025 год. 1.4. Сведения об акционерах. Акционеры Общества по состоянию на 31.12.2025: "
         "Ф.И.О. Количество акций Доля, % Петров Пётр Петрович 254 56,3380 Сидоров Сидор Сидорович 94 26,4789 "
         "АО «Нарт Инвест» (ИНН 0901000006) 7 16,9831. ")


def test_table_row_is_accepted_under_the_owners_header():
    # строка таблицы акционеров («Очаково», скан 2025): слово «акционер» — в шапке перед строкой, а не в цитате
    row = person(56.338, "Петров Пётр Петрович 254 56,3380")
    company = holder(object_inn="0901000006", share=16.9831, quote="АО «Нарт Инвест» (ИНН 0901000006) 7 16,9831")
    assert girbo.accept(row, TABLE) and girbo.accept(company, TABLE)
    far = TABLE + "x" * girbo.HEADER + " Петров Пётр Петрович 254 56,3380"
    assert not girbo.accept(row, far.replace("Петров Пётр Петрович 254 56,3380 ", "", 1))


def test_owners_header_does_not_vouch_for_officers_registrars_or_related_parties():
    director = person(None, "Генеральный директор — Петров Пётр Петрович")
    assert not girbo.accept(director, TABLE + director.quote + ".")
    # регистратор рядом со строкой — пропущенное звено лучше неверного
    registrar = "Реестр акционеров Общества ведёт АО «Регистратор». Петров Пётр Петрович 254 56,3380."
    assert not girbo.accept(person(56.338, "Петров Пётр Петрович 254 56,3380"), registrar)
    # «связанные стороны» и «уставный капитал» — шапки не таблицы владельцев: там дочерние общества и суммы
    related = "Операции со связанными сторонами: ООО «Дочка Плюс» (ИНН 0901000006) 100."
    assert not girbo.accept(holder(object_name="ООО «Дочка Плюс»", share=100.0,
                                   quote="ООО «Дочка Плюс» (ИНН 0901000006) 100"), related)


def test_inn_from_the_quote_names_the_russian_owner(con):
    ao(con)
    assert girbo.write(con, AO, [holder()], source(con), None, counts()) == 1
    assert rows(con) == [("owner", "org:ru:0901000006", 100.0)]
    new = con.execute("SELECT name, owners_checked_at FROM org WHERE id = 'ru:0901000006'").fetchone()
    # название — ИНН: текст из ответа LLM в org.name не идёт; настоящее название и выписку принесёт ночной шаг owners
    assert tuple(new) == ("0901000006", None)


def lost(asked: list):
    """Поиск по названию, который ничего не находит; запросы — в asked."""
    return lambda name: asked.append(name)


def test_inn_next_to_another_ten_digit_number_is_not_trusted(con):
    # в цитате два ИНН — регистратора и акционера: чей какой, программа не знает — акционер ищется по названию
    ao(con)
    quote = "Оценщик — ООО «Икс» (ИНН 0902000009). Единственным акционером является АО «Нарт Инвест» (ИНН 0901000006)"
    asked = []
    girbo.write(con, AO, [holder(quote=quote)], source(con), lost(asked), counts())
    assert asked == ["АО «Нарт Инвест»"] and rows(con) == []


def test_inn_with_a_wrong_check_digit_is_not_trusted(con):
    # ошибка распознавания в одной цифре: такого юрлица нет — на сайте появился бы призрак
    ao(con)
    typo = holder(object_inn="0901000016", quote=QUOTE.replace("0901000006", "0901000016"))
    asked = []
    girbo.write(con, AO, [typo], source(con), lost(asked), counts())
    assert asked == ["АО «Нарт Инвест»"]
    assert con.execute("SELECT COUNT(*) FROM org WHERE inn = '0901000016'").fetchone()[0] == 0


def test_inn_of_a_known_org_with_another_name_is_not_trusted(con):
    # под этим ИНН в базе уже есть юрлицо с другим названием: ИНН в цитате — не акционера
    ao(con)
    store.upsert_org(con, store.Org(id="ru:0901000006", name='АО "ВТБ РЕГИСТРАТОР"', kind="ru", inn="0901000006"))
    asked = []
    girbo.write(con, AO, [holder()], source(con), lost(asked), counts())
    assert asked == ["АО «Нарт Инвест»"] and rows(con) == []


def test_existing_org_keeps_its_registry_name(con):
    ao(con)
    store.upsert_org(con, store.Org(id="ru:0901000006", name='АО "НАРТ ИНВЕСТ"', kind="ru", inn="0901000006"))
    girbo.write(con, AO, [holder()], source(con), None, counts())
    assert con.execute("SELECT name FROM org WHERE id = 'ru:0901000006'").fetchone()[0] == 'АО "НАРТ ИНВЕСТ"'


def test_inn_not_in_quote_is_ignored_and_name_is_searched(con):
    ao(con)
    asked = []

    def found(name):
        asked.append(name)
        return store.upsert_org(con, store.Org(id="ru:5000000002", name=name, kind="ru", inn="5000000002"))

    girbo.write(con, AO, [holder(object_inn="7700000000")], source(con), found, counts())  # ИНН придуман моделью
    assert asked == ["АО «Нарт Инвест»"] and rows(con) == [("owner", "org:ru:5000000002", 100.0)]


def test_unresolved_russian_owner_is_counted_not_written(con):
    ao(con)
    c = counts()
    assert girbo.write(con, AO, [holder(object_inn=None)], source(con), lambda name: None, c) == 0
    assert c["unresolved"] == 1 and rows(con) == []


def test_egrul_failure_is_not_an_unresolved_owner(con):
    # сбой ЕГРЮЛ при поиске акционера — не «юрлицо не нашлось»: шаг повторит документ, а не закроет АО на год
    ao(con)

    def down(name):
        raise EgrulError("egrul.nalog.ru: HTTP 502")

    with pytest.raises(EgrulError):
        girbo.write(con, AO, [holder(object_inn=None)], source(con), down, counts())


def test_egrul_captcha_is_not_swallowed(con):
    ao(con)

    def captcha(name):
        raise EgrulLimit("egrul.nalog.ru просит капчу")

    with pytest.raises(EgrulLimit):
        girbo.write(con, AO, [holder(object_inn=None)], source(con), captcha, counts())


def test_foreign_owner_from_cyrillic_name(con):
    ao(con)
    lotte = holder(object_name="Лотте Хотэл Холдингс Юроуп Б.В.", object_country="NL", object_inn=None)
    girbo.write(con, AO, [lotte], source(con), None, counts())
    ((relation, obj, share),) = rows(con)
    org = con.execute("SELECT kind, country, name_en FROM org WHERE 'org:' || id = ?", (obj,)).fetchone()
    assert relation == "owner" and share == 100.0 and tuple(org) == ("foreign", "NL", None)  # кириллица — не name_en


def test_persons_are_one_end_with_summed_share(con):
    ao(con)
    girbo.write(con, AO, [person(56.338, "первому акционеру принадлежит 56,338% акций"),
                          person(15.493, "второму акционеру принадлежит 15.493 % акций")], source(con), None, counts())
    assert rows(con) == [("chain_end", "end:persons", pytest.approx(71.831))]


def test_persons_share_unknown_when_any_is_missing(con):
    ao(con)
    girbo.write(con, AO, [person(60.0, "акционеру принадлежит 60% акций"), person(None)], source(con), None, counts())
    assert rows(con) == [("chain_end", "end:persons", None)]


def test_mixed_shareholders_give_owner_and_persons(con):
    ao(con)
    company = holder(share=60.0, quote="АО «Нарт Инвест» (ИНН 0901000006) принадлежит 60% акций Общества")
    girbo.write(con, AO, [company, person(40.0, "остальные 40% акций принадлежат физическому лицу")], source(con), None,
                counts())
    assert rows(con) == [("chain_end", "end:persons", 40.0), ("owner", "org:ru:0901000006", 60.0)]


def test_share_that_is_not_in_the_quote_is_dropped(con):
    # доля — из ответа LLM: числа, которого нет в цитате, модель могла придумать; звено пишется без доли
    ao(con)
    girbo.write(con, AO, [holder(share=55.0)], source(con), None, counts())
    assert rows(con) == [("owner", "org:ru:0901000006", None)]


def test_state_shares_are_summed_into_one_end(con):
    # утверждение одно на (субъект, конец, источник): доля второго акционера-государства не должна теряться
    ao(con)
    federal = holder(object_type="state", object_name="Российская Федерация", object_inn=None, share=25.0,
                     quote="Российской Федерации принадлежит 25% акций Общества")
    region = holder(object_type="state", object_name="Краснодарский край", object_inn=None, share=30.0,
                    quote="Краснодарскому краю принадлежит 30% акций Общества")
    girbo.write(con, AO, [federal, region], source(con), None, counts())
    assert rows(con) == [("chain_end", "end:state", 55.0)]


def test_ultimate_persons_only_without_direct_holders(con):
    ao(con)
    parent = holder(role="ultimate", object_name="Lotte Corporation", object_country="KR", object_inn=None)
    c = counts()
    girbo.write(con, AO, [person(None, role="ultimate"), parent], source(con), None, c)
    assert rows(con) == [("chain_end", "end:persons", None)] and c["ultimate_only"] == 1


def test_ultimate_is_ignored_next_to_direct_holders(con):
    ao(con)
    girbo.write(con, AO, [holder(), person(None, role="ultimate")], source(con), None, counts())
    assert rows(con) == [("owner", "org:ru:0901000006", 100.0)]


def test_state_end_and_self_reference_skipped(con):
    ao(con)
    state = holder(object_type="state", object_name="Российская Федерация", object_inn=None, share=25.5,
                   quote="Российской Федерации принадлежит 25,5% акций Общества")
    me = holder(object_name="АО «Закрытое»", object_inn="5000000000",
                quote="Общество АО «Закрытое» (ИНН 5000000000) владеет собственными акциями")
    girbo.write(con, AO, [state, me], source(con), None, counts())
    assert rows(con) == [("chain_end", "end:state", 25.5)]


def test_no_person_data_reaches_the_database(con):
    ao(con)
    girbo.write(con, AO, [person(100.0, "единственный акционер Общества Петров Пётр Петрович, ИНН 500000000001")],
                source(con), None, counts())
    assert find_leaks(db.dump_text(con), ["Петров Пётр Петрович", "Петров"]) == []


@pytest.mark.parametrize("header", ["По состоянию на 31.12.{} акционеры Общества",
                                    "Акционеры Общества с 01.01.2024 по 31.12.{}"])
def test_date_of_shareholder_table_outside_quote(header):
    row = "АО «Нарт Инвест» (ИНН 0901000006) 100%"
    old, new = (header.format(year) + " " + row for year in (2024, 2025))
    for text, expected in [(old, False), (new, True), (old + " " + new, True), (new + " " + old, True)]:
        assert girbo.accept(holder(quote=row), text, as_of="2025-12-31") is expected


@pytest.mark.parametrize("form", ["МКПАО", "МКАО", "МКООО", "ФГУП", "СООО", "ИООО"])
def test_additional_company_forms(form):
    name = f"{form} Север"
    quote = f"Акционером общества является {name} с долей 100%"
    assert girbo.accept(holder(object_name=name, quote=quote), quote)


def test_duplicate_mentions_prefer_documented_share(con):
    ao(con)
    mentions = [holder(share=None), holder()]
    assert girbo.write(con, AO, mentions, source(con), None, counts()) == 1
    assert con.execute("SELECT share_exact FROM claim").fetchone()[0] == 100
    for name in ["ИП Иванов Foods", "ТОО Фудс 123456789012"]:
        quote = f"Акционером общества является {name} с долей 100%"
        assert not girbo.accept(holder(object_name=name, object_country="KZ", quote=quote), quote)
