"""Замена файлов и каталогов без промежуточного состояния на диске: после сбоя остаётся прежнее или новое целиком."""
from __future__ import annotations

import shutil
from pathlib import Path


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
        target.rename(old)
    try:
        new.rename(target)
    except OSError:
        if old.exists():
            old.rename(target)
        raise
    shutil.rmtree(old, ignore_errors=True)
