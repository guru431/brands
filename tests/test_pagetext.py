"""Текст страниц для gaps и recheck: HTML без скриптов и стилей, PDF — выбранные страницы."""
import io
import zipfile

import pytest

from brands import pagetext
from samples import esef_package, tiny_pdf

LISTED = "Coca-Cola HBC AG is listed on the London Stock Exchange."


def test_html_drops_scripts_and_styles_and_keeps_blocks():
    page = ("<html><head><title>Заголовок</title><style>.x{color:red}</style></head><body>"
            "<script>var owner = 'Иванов';</script><nav>Меню</nav>"
            "<div>АО «Мултон» &mdash; <b>входит</b> в&nbsp;группу Coca-Cola HBC.</div><p>Второй абзац</p></body></html>")
    text = pagetext.text_of(page.encode("utf-8"), "text/html; charset=utf-8")
    assert text == "АО «Мултон» — входит в группу Coca-Cola HBC.\nВторой абзац"


def test_html_drops_site_menu_header_footer_and_aside_but_keeps_article_header():
    # меню и подвал не должны вытеснять нужный абзац за llm.MAX_TEXT; заголовок статьи внутри article остаётся
    page = ("<html><body><header><a>Главная</a><a>Контакты</a></header><nav>Меню</nav>"
            "<main><article><header><h1>О компании</h1></header><p>Компания входит в группу ЭН+.</p>"
            "<aside>Читайте также</aside></article></main><footer>© 2026 Все права защищены</footer></body></html>")
    assert pagetext.text_of(page.encode("utf-8"), "text/html") == "О компании\nКомпания входит в группу ЭН+."


def test_html_charset_from_meta_when_header_has_none():
    page = ('<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1251"></head>'
            "<body><p>Акционеры общества</p></body></html>")
    assert pagetext.text_of(page.encode("cp1251"), "text/html") == "Акционеры общества"


def test_quoted_charset_in_the_header_is_understood():
    page = "<html><body><p>Акционеры общества</p></body></html>".encode("cp1251")
    assert pagetext.text_of(page, 'text/html; charset="windows-1251"') == "Акционеры общества"


@pytest.mark.parametrize("ctype", ["text/html", "text/plain"])
def test_undeclared_cp1251_is_detected_when_bytes_are_not_utf8(ctype):
    page = "<p>Акционеры общества</p>" if ctype == "text/html" else "Акционеры общества"
    assert pagetext.text_of(page.encode("cp1251"), ctype) == "Акционеры общества"
    assert pagetext.text_of(page.encode("utf-8"), ctype) == "Акционеры общества"


def test_html_without_closing_head_keeps_the_body():
    # в HTML5 </head> необязателен — без него текст страницы не должен пропадать
    page = "<html><head><title>Заголовок</title><meta charset=utf-8><body><p>Акционеры общества</p></body></html>"
    assert pagetext.text_of(page.encode("utf-8"), "text/html") == "Акционеры общества"


def test_pdf_reads_only_requested_pages():
    pdf = tiny_pdf("Cover page", LISTED, "Appendix")
    assert pagetext.text_of(pdf, "application/pdf", pdf_pages="2") == LISTED
    assert pagetext.text_of(pdf, "application/octet-stream").splitlines() == ["Cover page", LISTED, "Appendix"]


@pytest.mark.parametrize("spec", ["0", "5-3", "a-b", "4-"])
def test_bad_page_range_is_an_error(spec):
    with pytest.raises(pagetext.PageTextError, match="диапазон"):
        pagetext.page_range(spec)


def test_pages_beyond_the_document_are_an_error():
    with pytest.raises(pagetext.PageTextError, match="запрошены 3-4"):
        pagetext.text_of(tiny_pdf("one"), "application/pdf", pdf_pages="3-4")
    with pytest.raises(pagetext.PageTextError, match="запрошены 1-3"):
        pagetext.text_of(tiny_pdf("one", "two"), "application/pdf", pdf_pages="1-3")


def test_esef_package_gives_the_text_of_its_report():
    # годовой отчёт из хранилища регулятора — zip: читается отчёт .xhtml, файлы таксономии в текст не идут
    package = esef_package("Direct subsidiary", "Coca-Cola HBC Holdings B.V., Amsterdam 100% 100%")
    assert pagetext.text_of(package, "application/zip") == ("Direct subsidiary\n"
                                                            "Coca-Cola HBC Holdings B.V., Amsterdam 100% 100%")


def test_archive_without_a_report_or_broken_is_an_error():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "no report here")
    with pytest.raises(pagetext.PageTextError, match="нет отчёта"):
        pagetext.text_of(buf.getvalue(), "application/zip")
    with pytest.raises(pagetext.PageTextError, match="архив не читается"):
        pagetext.text_of(b"PK\x03\x04 broken", "application/zip")
    # оборванная загрузка: оглавление архива цело, а сжатые данные отчёта испорчены — zlib.error, не BadZipFile;
    # это ошибка страницы, а не падение шага gaps
    package = bytearray(esef_package("Direct subsidiary " * 200))
    start = package.index(b"T01.xhtml") + len(b"T01.xhtml")
    package[start + 4:start + 40] = b"\xff" * 36
    with pytest.raises(pagetext.PageTextError, match="архив не читается"):
        pagetext.text_of(bytes(package), "application/zip")


def test_broken_pdf_and_other_types_are_errors():
    with pytest.raises(pagetext.PageTextError, match="PDF не читается"):
        pagetext.text_of(b"%PDF-1.4 broken", "application/pdf")
    with pytest.raises(pagetext.PageTextError, match="не HTML и не PDF"):
        pagetext.text_of(b"\x89PNG", "image/png")


def test_hidden_elements_are_not_evidence():
    from brands.pagetext import html_text

    text = html_text(b'<div hidden><div>no</div></div><input hidden><p style="display: None !important">no</p>'
                     b'<span style="color:red;visibility:hidden">no</span><p>visible</p>')
    assert "no" not in text and "visible" in text
