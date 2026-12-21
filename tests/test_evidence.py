import pytest

from brands import evidence

PAGE = ("Отчёт за 2025 год.\nCoca-Cola HBC AG is listed on the  London Stock Exchange (LSE: CCH) "
        "and has a secondary listing on the Athens Exchange.")


def test_normalize_text():
    assert evidence.normalize_text("«Кока-Кола»  ЁЛКА — тест") == '"кока-кола" елка - тест'


def test_verify_quote_accepts_normalized_match():
    quote = "Coca-Cola HBC AG is listed on the London Stock Exchange (LSE: CCH)"
    assert evidence.verify_quote(quote, PAGE, mentions=["Coca-Cola HBC AG"])


@pytest.mark.parametrize("quote,mentions", [
    ("is listed", []),                                                        # слишком короткая
    ("Coca-Cola HBC AG is listed on the New York Stock Exchange", []),        # нет в тексте
    ("Coca-Cola HBC AG is listed on the London Stock Exchange", ["PepsiCo Inc."]),  # не упоминает нужное
])
def test_verify_quote_rejects(quote, mentions):
    assert not evidence.verify_quote(quote, PAGE, mentions=mentions)


def test_mention_is_a_word_start_not_a_piece_of_another_word():
    page = ("Единственным участником ООО «Карена Плюс» является АО «Нарт Инвеста» — так в отчёте склоняют название. "
            "Продукты питания выпускает фабрика.")
    about_karena = "Единственным участником ООО «Карена Плюс» является"
    assert not evidence.verify_quote(about_karena, page, mentions=["ООО «Арена»"])  # «арена» — внутри «Карена»
    assert evidence.verify_quote(about_karena, page, mentions=["ООО «Карена Плюс»"])
    assert evidence.verify_quote("является АО «Нарт Инвеста» — так в отчёте", page, mentions=["АО «Нарт Инвест»"])
    assert evidence.verify_quote("Продукты питания выпускает фабрика", page, mentions=["ООО «Продукт»"])
    # предпроверка страницы — по тому же правилу: страница, где «арена» есть только внутри «Карена», не годится
    assert not evidence.mentions_any(page, ["ООО «Арена»"])
    assert evidence.mentions_any(page, ["ООО «Карена Плюс»"]) and evidence.mentions_any(page, ["АО «Нарт Инвест»"])


def test_quote_ref_is_normalized_hash():
    ref = evidence.quote_ref("A  b «c»")
    assert ref == evidence.quote_ref('a b "c"') and ref.startswith("sha256:") and len(ref) == 71


@pytest.mark.parametrize("url,domain", [
    ("https://www.kommersant.ru/doc/1", "kommersant.ru"),
    ("https://news.example.co.uk/x", "example.co.uk"),
    ("https://a.b.msk.ru/y", "b.msk.ru"),
])
def test_registrable_domain(url, domain):
    assert evidence.registrable_domain(url) == domain
