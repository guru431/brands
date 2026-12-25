from brands import persons
from brands.persons import find_leaks, foreign_holder_is_org, is_individual, is_person_inn


def test_is_individual():
    assert is_individual("ИП Сидоров Сидор Сидорович")
    assert is_individual("и.п. Петров П.П.")
    assert is_individual("Индивидуальный предприниматель Петров")
    assert is_individual("Глава КФХ Иванов И.И.")
    assert not is_individual("ООО «Сады Придонья»")
    assert not is_individual("АО «Типография»")
    assert not is_individual(None)


def test_is_person_inn():
    assert is_person_inn("770000000001")
    assert not is_person_inn("7701215046")
    assert not is_person_inn(None)
    assert not is_person_inn("")


def test_foreign_holder_is_org():
    assert foreign_holder_is_org("Сосьете де Продюи Нестле СА")
    assert foreign_holder_is_org("Société des Produits Nestlé S.A.")
    assert foreign_holder_is_org("The Coca-Cola Company")
    assert foreign_holder_is_org("Coca-Cola HBC Holdings B.V.")
    assert not foreign_holder_is_org("John Smith")
    assert not foreign_holder_is_org("Жан Дюпон")


def test_dotted_initials_after_one_word_are_not_a_legal_form():
    # «Ivanov B.V.» — фамилия с инициалами, а не нидерландская B.V.: две буквы с точками считаются формой юрлица
    # только после названия из двух и более слов
    for name in ("Ivanov B.V.", "PETROV S.A.", "Sidorov N.V"):
        assert not foreign_holder_is_org(name), name
    assert foreign_holder_is_org("Royal Friesland N.V.")
    assert foreign_holder_is_org("Heineken NV")  # без точек инициалы не пишут
    assert foreign_holder_is_org("Ferrero S.p.A.")


def test_find_leaks_reports_person_inn_but_not_ogrn():
    assert find_leaks(["ИНН 770000000001", "ОГРН 1027700173533", "ИНН 7701215046"]) == ["770000000001"]


def test_find_leaks_reports_forbidden_strings_case_insensitive():
    assert find_leaks(["Учредитель ИВАНОВ ИВАН"], forbidden=["Иванов Иван"]) == ["иванов иван"]


def test_find_leaks_ignores_digits_inside_hashes():
    assert find_leaks(["sha256:ab123456789012cd", "x0123456789012"]) == []
    assert find_leaks(["ИНН770000000001"]) == ["770000000001"]


def test_find_leaks_ignores_uuid_tail_but_not_inn_after_dash():
    # последняя группа UUID бывает из одних цифр — это не ИНН (приёмка 2026-10-10: 49 таких «утечек» в кеше)
    assert find_leaks(['"id":"0f3c9a2e-7b1d-4a1b-9c3d-123456789012"', "0F3C9A2E-7B1D-4A1B-9C3D-123456789012"]) == []
    assert find_leaks(["ИНН-770000000001"]) == ["770000000001"]
    assert find_leaks(["владелец 770000000001 и 2026-770000000002"]) == ["770000000001", "770000000002"]


def test_mask_person_inns():
    assert persons.mask_person_inns("артикул 770000000001, ГОСТ 31981-2013") == "артикул <ИНН>, ГОСТ 31981-2013"
    assert persons.find_leaks([persons.mask_person_inns("ИНН 500000000001")]) == []


def test_individual_forms_do_not_become_foreign_companies():
    for name in ("ИП_Иванов Foods", "И.П.Иванов Group", "К.Ф.Х. Иванов", "Индивидуального   предпринимателя",
                 "крестьянское (фермерское) хозяйство"):
        assert is_individual(name) and not foreign_holder_is_org(name)
    assert not is_individual("Типография Чипсы")
    assert not is_person_inn("²" * 12)
