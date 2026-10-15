"""Замена файлов и каталогов без промежуточного состояния на диске: после сбоя остаётся прежнее или новое целиком."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

RENAME_ATTEMPTS = 5
RENAME_PAUSE = 0.2  # с между попытками переименования


def write_atomic(path: Path, content: bytes) -> None:
    """Файл пишется под временным именем и переименовывается: недописанного файла под именем path не бывает."""
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(content)
    tmp.replace(path)


def replace_dir(new: Path, target: Path) -> None:
    """Каталог new встаёт на место target. Прежний каталог сначала отодвигается и удаляется последним: каталог не
    переименовать поверх непустого, а удалить прежний заранее — значит остаться без него, если new не встанет."""
    old = target.with_name(target.name + ".old")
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
