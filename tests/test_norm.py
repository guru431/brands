import pytest

from brands import norm
from brands.norm import is_generic, match_key, norm_name, org_query, slugify, translit


def test_is_generic_compares_words_not_strings():
    phrases = ["вода газированная", "минеральная", "газированный напиток", "квас", "хлебный"]
    assert is_generic("Вода минеральная", phrases)
    assert is_generic("Напиток газированный", phrases)
    assert is_generic("КВАС Хлебный", phrases)
    assert not is_generic("Квас Очаковский", phrases)
    assert not is_generic("!!!", phrases)


def test_norm_name_lowercases_and_strips_marks_and_quotes():
    assert norm_name("  «Ёлки®»  ") == "елки"
    assert norm_name('Моя   "Семья"') == "моя семья"
    # NFKC раскладывает «™» в буквы «TM»: знак убирается раньше, иначе «Любимый™» — другой бренд, чем «Любимый»
    assert norm_name("Любимый™") == "любимый" and match_key("Любимый™") == match_key("Любимый")


def test_match_key_equates_case_script_and_quotes():
    assert match_key("Rich") == match_key("RICH") == match_key("Рич") == "rich"
    assert match_key("«Моя семья»") == match_key("МОЯ СЕМЬЯ") == "moyasemya"
    assert match_key("Добрый") == "dobryy"


def test_translit():
    assert translit("щука и ёж") == "shchuka i ezh"


def test_skeleton_recognizes_ch_before_single_c():
    assert norm.skeleton("Чайбург") == norm.skeleton("Tschaiburg") == norm.skeleton("Tsaiburg") == "sbrg"
    assert norm.skeleton("Хайбург") == "hbrg"


def test_org_query_removes_russian_legal_forms():
    assert org_query("ООО «Сады Придонья»") == "сады придонья"
    assert org_query('Акционерное общество "Мултон"') == "мултон"
    assert org_query("Общество с ограниченной ответственностью «Мултон Партнерс»") == "мултон партнерс"
    assert org_query("Coca-Cola HBC AG") == "coca-cola hbc ag"


def test_slugify():
    assert slugify("Добрый") == "dobryy"
    assert slugify("Моя семья") == "moya-semya"
    assert slugify("!!!") == "brand"


@pytest.mark.parametrize("label, org, kind", [
    ("Марс", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "МАРС"', "exact"),
    ("Mars", 'ООО "МАРС"', "exact"),                                   # латиница этикетки и кириллица реестра
    ("Мондэлис Русь", "ООО \"МОН'ДЭЛИС РУСЬ\"", "exact"),               # апостроф реестра
    ("L’Oréal", "АКЦИОНЕРНОЕ ОБЩЕСТВО \"Л'ОРЕАЛЬ\"", "exact"),           # диакритика этикетки
    ("Эйч энд Эн", 'АО "ЭЙЧ ЭНД ЭН"', "exact"),
    ("Procter & Gamble", 'ООО "ПРОКТЕР ЭНД ГЭМБЛ"', "skeleton"),
    ("Beiersdorf", 'ООО "БАЙЕРСДОРФ"', "skeleton"),
    ("Zuegg", "ZUEGG S.P.A.", "exact"),                                 # зарубежная форма отбрасывается
    ("Ferrero", "Ferrero Ardennes S.A.", "prefix"),
    ("Мултон", 'ООО "МУЛТОН ПАРТНЕРС"', "prefix"),
    ("Нестле", 'ООО "НЕСТЛЕ РОССИЯ"', "prefix"),
    ("Марс", 'ООО "МАРСЕЛЬ"', None),       # ключ короче 5 знаков частичного совпадения не даёт, скелет короче 4
    ("Марс", 'ООО "МИР"', None),
])
def test_org_match(label, org, kind):
    assert norm.org_match(label, org) == kind


def test_ascii_key_keeps_letters_with_diacritics():
    assert norm.ascii_key("L’Oréal") == "loreal" and norm.match_key("L’Oréal") == "loral"
