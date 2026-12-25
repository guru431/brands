"""Текст пояснений: слой pypdf, распознавание только страниц без слоя (подставной запуск команд)."""
import subprocess
from pathlib import Path

import pytest

from brands import ocr
from samples import tiny_pdf

LAYER = "Balance sheet notes for the year 2025, all amounts in thousands of roubles."  # длиннее MIN_LAYER


class FakeRun:
    """pdftoppm кладёт PNG рядом с PDF, tesseract отдаёт текст страницы; fail — номер страницы, где tesseract падает."""

    def __init__(self, texts: dict[int, str], fail: int | None = None):
        self.texts, self.fail = texts, fail
        self.cmds: list[list[str]] = []
        self.envs: list[dict | None] = []

    def __call__(self, cmd, **kwargs):
        self.cmds.append(cmd)
        self.envs.append(kwargs.get("env"))
        assert kwargs["timeout"] == ocr.PAGE_TIMEOUT and kwargs["check"]
        if cmd[0] == "pdftoppm":
            Path(cmd[-1] + ".png").write_bytes(b"png")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        number = int(Path(cmd[1]).stem[1:])
        if number == self.fail:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, self.texts[number].encode("utf-8"), b"")


def test_only_pages_without_layer_are_recognized_in_order(monkeypatch):
    monkeypatch.setenv("GATEWAY_KEY_BRANDS", "private")
    run = FakeRun({2: "Акционеры общества — АО «Нарт Инвест» и Example Holdings B.V."})
    texts, scanned = ocr.page_texts(tiny_pdf(LAYER, "", LAYER), max_pages=80, workers=2, run=run)
    assert scanned == 1 and texts[1] == "Акционеры общества — АО «Нарт Инвест» и Example Holdings B.V."
    assert LAYER in texts[0] and LAYER in texts[2]
    assert [c[0] for c in run.cmds] == ["pdftoppm", "tesseract"]
    assert all("GATEWAY_KEY_BRANDS" not in env for env in run.envs)
    pdftoppm, tesseract = run.cmds
    assert pdftoppm[pdftoppm.index("-f") + 1] == "2" and "-gray" in pdftoppm and "300" in pdftoppm
    assert tesseract[tesseract.index("-l") + 1] == "rus+eng" and tesseract[tesseract.index("--psm") + 1] == "1"


def test_tesseract_runs_single_threaded():
    # параллельность задают ocr_workers: tesseract с потоками OpenMP на каждый процесс занимал по 3,5 ядра, и на
    # загруженном debian страница не укладывалась в PAGE_TIMEOUT (замер 2026-10-14, «Очаково», стр. 41)
    run = FakeRun({1: "текст"})
    ocr.page_texts(tiny_pdf(""), max_pages=80, workers=4, run=run)
    assert run.envs[1]["OMP_THREAD_LIMIT"] == "1" and "PATH" in run.envs[1]


def test_text_pdf_needs_no_tools():
    run = FakeRun({})
    texts, scanned = ocr.page_texts(tiny_pdf(LAYER), max_pages=80, workers=4, run=run)
    assert scanned == 0 and run.cmds == [] and LAYER in texts[0]


def test_too_long_document_is_not_read():
    with pytest.raises(ocr.TooLong):
        ocr.page_texts(tiny_pdf(LAYER, LAYER, LAYER), max_pages=2, workers=1, run=FakeRun({}))


def test_failed_page_is_an_error_and_images_are_removed():
    run = FakeRun({1: "x", 2: "y"}, fail=2)
    with pytest.raises(ocr.OcrError, match="страница 2"):
        ocr.page_texts(tiny_pdf("", ""), max_pages=80, workers=1, run=run)
    assert not Path(run.cmds[0][-2]).parent.exists()  # временный каталог документа удалён вместе с картинками


def test_page_image_is_removed_right_after_recognition():
    # картинки не копятся до конца документа: 80 страниц при 300 dpi на tmpfs — это память
    left: list[list[str]] = []

    class Watching(FakeRun):
        def __call__(self, cmd, **kwargs):
            if cmd[0] == "pdftoppm":
                left.append(sorted(p.name for p in Path(cmd[-1]).parent.glob("*.png")))
            return super().__call__(cmd, **kwargs)

    ocr.page_texts(tiny_pdf("", ""), max_pages=80, workers=1, run=Watching({1: "x", 2: "y"}))
    assert left == [[], []]  # к отрисовке второй страницы картинки первой уже нет


def test_stale_leftovers_of_a_killed_run_are_swept(tmp_path, monkeypatch):
    # процесс убит посреди документа (SIGKILL, OOM): PDF с ФИО остался во временном каталоге — убирается следующим
    # запуском; свежий каталог (идущий рядом запуск) не трогается
    import datetime as dt
    import os

    from brands import clock

    monkeypatch.setattr(ocr.tempfile, "gettempdir", lambda: str(tmp_path))
    for name, age in (("girbo-old", ocr.STALE_HOURS + 1), ("girbo-live", 1), ("other-old", ocr.STALE_HOURS + 1)):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "notes.pdf").write_bytes(b"%PDF")
        stamp = (clock.now() - dt.timedelta(hours=age)).timestamp()
        os.utime(folder, (stamp, stamp))
    ocr.sweep()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["girbo-live", "other-old"]


def test_broken_pdf_is_an_error():
    with pytest.raises(ocr.OcrError, match="PDF не читается"):
        ocr.page_texts(b"%PDF-1.4 broken", max_pages=80, workers=1, run=FakeRun({}))


def test_pdf_encrypted_with_aes_and_empty_password_is_read():
    # пояснения ГИР БО бывают зашифрованы AES-256 только ради запрета копирования (пароль открытия пустой): без
    # cryptography pypdf бросал DependencyError, и документ не читался неделя за неделей (2026-10-25, ru:0255000046)
    import io

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(tiny_pdf(LAYER))))
    writer.encrypt(user_password="", owner_password="owner", algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    texts, scanned = ocr.page_texts(out.getvalue(), max_pages=80, workers=1, run=FakeRun({}))
    assert scanned == 0 and LAYER in texts[0]


def test_tools_missing_names_what_to_install(monkeypatch):
    monkeypatch.setattr(ocr.shutil, "which", lambda tool: None if tool == "pdftoppm" else "/usr/bin/" + tool)

    def langs(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"List of available languages (2):\neng\nosd\n", b"")

    assert ocr.tools_missing(run=langs) == ["pdftoppm", "язык rus для tesseract"]


def test_tools_missing_needs_orientation_data(monkeypatch):
    # автоповорот (--psm 1) без данных osd не работает: повёрнутые сканы дали бы мусор при ocr=ok
    monkeypatch.setattr(ocr.shutil, "which", lambda tool: "/usr/bin/" + tool)

    def langs(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"List of available languages (2):\neng\nrus\n", b"")

    assert ocr.tools_missing(run=langs) == ["данные osd для tesseract (автоповорот)"]


@pytest.mark.slow
def test_real_tesseract_reads_a_rendered_page(tmp_path):
    if ocr.tools_missing():
        pytest.skip("нет tesseract с языком rus или pdftoppm (есть на debian)")
    path = tmp_path / "notes.pdf"
    path.write_bytes(tiny_pdf("SHARE CAPITAL 1305812"))
    assert "1305812" in ocr._recognize(path, 1, ocr._run).replace(" ", "")
