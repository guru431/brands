"""Замена файлов и каталогов без промежуточного состояния на диске: после сбоя остаётся прежнее или новое целиком."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

RENAME_ATTEMPTS = 5
RENAME_PAUSE = 0.2  # с между попытками переименования


def write_atomic(path: Path, content: bytes) -> None:
    """Сброс содержимого перед заменой; на POSIX — ещё и каталога после неё (сохранность при сбое питания)."""
    tmp = path.with_name(path.name + ".part")
    try:
        with tmp.open("wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def replace_dir(new: Path, target: Path) -> None:
    """Каталог new встаёт на место target. Прежний каталог сначала отодвигается и удаляется последним: каталог не
    переименовать поверх непустого, а удалить прежний заранее — значит остаться без него, если new не встанет."""
    old = target.with_name(target.name + ".old")
    if not target.exists() and old.exists():
        _rename(old, target)
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        _rename(target, old)
    try:
        _rename(new, target)
    except OSError:
        if old.exists():
            _rename(old, target)
        raise
    shutil.rmtree(old, ignore_errors=True)


def _rename(src: Path, dst: Path) -> None:
    """Переименование с повтором при PermissionError: на Windows каталог с только что записанными файлами ненадолго
    держит антивирус или индексатор (WinError 5), через миг переименование проходит."""
    for attempt in range(RENAME_ATTEMPTS):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if attempt + 1 == RENAME_ATTEMPTS:
                raise
        time.sleep(RENAME_PAUSE)
