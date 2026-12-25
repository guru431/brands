"""Текст PDF пояснений ГИР БО: текстовый слой (pypdf), а страницы без него — Tesseract на debian (спецификация
2026-10-11-brands-stage2b-girbo, 4.1–4.2). Картинки страниц живут только во временном каталоге документа."""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from brands import clock
from brands.fsutil import parser_env

MIN_LAYER = 50       # текстовый слой короче — страница считается сканом
# секунд на отрисовку и на распознавание страницы: плотная таблица распознаётся ~100 с даже без соседних процессов
# (2026-10-25, ru:7104002125, стр. 24), и при 120 с такая страница роняла документ
PAGE_TIMEOUT = 300
STALE_HOURS = 4      # временный каталог старше — остаток убитого запуска: дольше не живёт ни один юнит с распознаванием


class OcrError(RuntimeError):
    """Документ не прочитан: PDF не разбирается или страница не распозналась. Текста документа в сообщении нет."""


class TooLong(OcrError):
    """Страниц больше предела: документ не читается (итог too_long, а не сбой)."""


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, **kwargs)


def layer_texts(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    try:
        return [page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages]
    except Exception as exc:  # pypdf бросает свои PdfReadError, PdfStreamError, ValueError, KeyError на испорченном файле
        raise OcrError(f"PDF не читается: {type(exc).__name__}") from exc


def _recognize(path: Path, number: int, run) -> str:
    """Страница number (с 1): pdftoppm → PNG 300 dpi в оттенках серого → tesseract rus с автоповоротом (--psm 1:
    без него повёрнутые сканы «Очаково» давали мусор). Tesseract — в один поток: параллельность задают ocr_workers,
    а потоки OpenMP в каждом процессе перегружали debian, и страницы не укладывались в PAGE_TIMEOUT."""
    stem = path.with_name(f"p{number}")
    try:
        run(["pdftoppm", "-r", "300", "-gray", "-png", "-singlefile", "-f", str(number), "-l", str(number),
             str(path), str(stem)], env=parser_env(), check=True, capture_output=True, timeout=PAGE_TIMEOUT)
        done = run(["tesseract", f"{stem}.png", "stdout", "-l", "rus+eng", "--psm", "1"], check=True,
                   capture_output=True, timeout=PAGE_TIMEOUT, env=parser_env())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise OcrError(f"страница {number}: {type(exc).__name__}") from exc
    finally:
        Path(f"{stem}.png").unlink(missing_ok=True)  # картинка не ждёт конца документа: на tmpfs это память
    return done.stdout.decode("utf-8", errors="replace")


def sweep() -> None:
    """Временные каталоги прошлых запусков, убитых посреди документа (SIGKILL, OOM): в них PDF пояснений с ФИО.
    Свежий каталог не трогается — рядом может идти другой запуск."""
    for folder in Path(tempfile.gettempdir()).glob("girbo-*"):
        try:
            if clock.now().timestamp() - folder.stat().st_mtime > STALE_HOURS * 3600:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:  # каталог уже убрал его хозяин
            continue


def page_texts(pdf: bytes, *, max_pages: int, workers: int, run=None) -> tuple[list[str], int]:
    """Текст каждой страницы по порядку и число распознанных; страниц больше max_pages — TooLong.
    run — запуск команды (subprocess.run), в тестах подменяется."""
    run = run or _run
    sweep()
    texts = layer_texts(pdf)
    if len(texts) > max_pages:
        raise TooLong(f"{len(texts)} стр. при пределе {max_pages}")
    scans = [i for i, text in enumerate(texts) if len(text.strip()) < MIN_LAYER]
    if scans:
        with tempfile.TemporaryDirectory(prefix="girbo-") as tmp:
            path = Path(tmp) / "notes.pdf"
            path.write_bytes(pdf)
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                for i, text in zip(scans, pool.map(lambda i: _recognize(path, i + 1, run), scans)):
                    texts[i] = text
            finally:
                pool.shutdown(wait=True, cancel_futures=True)  # сбой страницы — остальные не распознаются зря
    return texts, len(scans)


def tools_missing(run=None) -> list[str]:
    """Чего не хватает для распознавания (строка ocr= в check-config): tesseract, его язык rus и данные osd
    (без них не работает автоповорот --psm 1), pdftoppm."""
    run = run or _run
    missing = [tool for tool in ("tesseract", "pdftoppm") if shutil.which(tool) is None]
    if "tesseract" not in missing:
        try:
            done = run(["tesseract", "--list-langs"], env=parser_env(), capture_output=True, timeout=30)
            langs = (done.stdout + done.stderr).decode("utf-8", errors="replace").split()
        except (OSError, subprocess.TimeoutExpired):
            langs = []
        if "rus" not in langs:
            missing.append("язык rus для tesseract")
        if "eng" not in langs:
            missing.append("язык eng для tesseract")
        if "osd" not in langs:
            missing.append("данные osd для tesseract (автоповорот)")
    return missing
