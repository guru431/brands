"""Текст страницы для LLM и проверки цитат: HTML без скриптов и стилей, PDF — выбранные страницы (pypdf), годовой
отчёт из пакета ESEF."""
from __future__ import annotations

import html.parser
import io
import re
import zipfile

DEFAULT_PDF_PAGES = "1-10"
# Отчёт в пакете ESEF: у Coca-Cola HBC за 2025 год — 48 МБ после распаковки; больше — не читается.
MAX_REPORT = 200 << 20
# не head: в HTML5 </head> необязателен, и без него пропало бы всё тело страницы.
# Меню, подвал и боковые колонки отброшены: иначе нужный абзац уходит за llm.MAX_TEXT.
_SKIP = {"script", "style", "noscript", "svg", "template", "title", "nav", "footer", "aside"}
# header — шапка сайта, но внутри article/main это заголовок статьи: там он остаётся
_CONTENT = {"article", "main"}
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "td", "th", "table", "section", "article", "main", "h1", "h2",
          "h3", "h4", "h5", "h6", "dd", "dt", "dl", "blockquote", "pre", "hr", "figcaption", "address"}
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([\w-]+)""", re.I)
_PAGES = re.compile(r"^(\d+)(?:-(\d+))?$")


class PageTextError(ValueError):
    pass


def page_range(spec: str | None) -> tuple[int, int]:
    """«45-47» → (45, 47); «3» → (3, 3); None — первые десять страниц."""
    m = _PAGES.match((spec or DEFAULT_PDF_PAGES).strip())
    first, last = (int(m.group(1)), int(m.group(2) or m.group(1))) if m else (0, 0)
    if first < 1 or last < first:
        raise PageTextError(f"диапазон страниц PDF не разобран: {spec!r}")
    return first, last


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.hidden: list[str] = []
        self.content = 0                 # глубина article/main
        self.headers: list[bool] = []    # открытые header: True — шапка сайта (отброшена)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        hidden = "hidden" in attributes or re.search(
            r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", attributes.get("style") or "", re.I)
        if hidden or self.hidden:
            if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                           "param", "source", "track", "wbr"}:
                self.hidden.append(tag)
            return
        if tag in _CONTENT:
            self.content += 1
        if tag == "header":
            self.headers.append(not self.content)
            if self.headers[-1]:
                self.skip += 1
            else:
                self.parts.append("\n")
        elif tag in _SKIP:
            self.skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag in self.hidden:
                del self.hidden[len(self.hidden) - 1 - self.hidden[::-1].index(tag):]
            return
        if tag in _CONTENT:
            self.content = max(0, self.content - 1)
        if tag == "header":
            if self.headers and self.headers.pop():
                self.skip = max(0, self.skip - 1)
            else:
                self.parts.append("\n")
        elif tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip and not self.hidden:
            self.parts.append(data)


def _charset(content_type: str) -> str | None:
    m = re.search(r"""charset\s*=\s*["']?([\w-]+)""", content_type, re.I)
    return m.group(1) if m else None


def _decode(content: bytes, charset: str | None) -> str:
    """Объявленная кодировка; без неё (или с неизвестной) — utf-8, а если байты не utf-8 — cp1251."""
    if charset:
        try:
            return content.decode(charset, errors="replace")
        except LookupError:  # неизвестная кодировка в заголовке или <meta>
            pass
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:  # старые русские сайты отдают cp1251, не объявляя её
        return content.decode("cp1251", errors="replace")


def html_text(content: bytes, charset: str | None = None) -> str:
    """Видимый текст HTML: блоки — отдельные строки, пробелы схлопнуты. Кодировка — из заголовка, иначе из <meta>."""
    if not charset:
        m = _META_CHARSET.search(content[:4096])
        charset = m.group(1).decode("ascii") if m else None
    parser = _Text()
    parser.feed(_decode(content, charset))
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def pdf_text(content: bytes, pages: str | None = None) -> str:
    """Текст страниц PDF `pages` («45-47»; по умолчанию до десяти). Явный диапазон должен помещаться целиком."""
    from pypdf import PdfReader

    first, last = page_range(pages)
    try:
        reader = PdfReader(io.BytesIO(content))
        total = len(reader.pages)
        if first > total or (pages and last > total):
            raise PageTextError(f"в PDF {total} стр., запрошены {first}-{last}")
        return "\n".join(reader.pages[i].extract_text() or "" for i in range(first - 1, min(last, total)))
    except PageTextError:
        raise
    except Exception as exc:  # pypdf бросает свои PdfReadError, ValueError, KeyError на испорченном файле
        raise PageTextError(f"PDF не читается: {exc}") from exc


def esef_text(content: bytes) -> str:
    """Текст годового отчёта из пакета ESEF — zip, каким отчёты эмитентов лежат в хранилищах регуляторов (FCA
    National Storage Mechanism): отчёт — самый большой .xhtml архива, остальное — файлы таксономии."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            reports = [i for i in z.infolist() if i.filename.lower().endswith((".xhtml", ".html", ".htm"))]
            if not reports:
                raise PageTextError("в архиве нет отчёта .xhtml")
            report = max(reports, key=lambda i: i.file_size)
            if report.file_size > MAX_REPORT:
                raise PageTextError(f"отчёт в архиве больше {MAX_REPORT >> 20} МБ")
            if report.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise PageTextError("неподдерживаемое сжатие отчёта")
            with z.open(report) as fh:
                body = fh.read(MAX_REPORT + 1)
            if len(body) > MAX_REPORT:
                raise PageTextError("превышен размер отчёта")
            return html_text(body)
    except PageTextError:
        raise
    except Exception as exc:  # BadZipFile, а на испорченных сжатых данных — zlib.error, EOFError, RuntimeError
        raise PageTextError(f"архив не читается: {exc}") from exc


def text_of(content: bytes, content_type: str, *, pdf_pages: str | None = None) -> str:
    """Текст ответа сервера: PDF (по типу или сигнатуре), пакет ESEF (zip), HTML, простой текст; другое —
    PageTextError."""
    ctype = content_type.split(";")[0].strip().lower()
    if ctype == "application/pdf" or content.startswith(b"%PDF"):
        return pdf_text(content, pdf_pages)
    if content.startswith(b"PK\x03\x04"):
        return esef_text(content)
    if ctype in ("text/html", "application/xhtml+xml"):
        return html_text(content, _charset(content_type))
    if ctype == "text/plain":
        return _decode(content, _charset(content_type)).strip()
    raise PageTextError(f"не HTML и не PDF: {content_type or 'тип не указан'}")
