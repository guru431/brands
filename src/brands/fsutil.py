"""Замена файлов и каталогов без промежуточного состояния на диске: после сбоя остаётся прежнее или новое целиком."""
from __future__ import annotations

import os
import re
import shutil
import time
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

RENAME_ATTEMPTS = 5
RENAME_PAUSE = 0.2  # с между попытками переименования


def write_atomic(path: Path, content: bytes) -> None:
    """Сброс содержимого перед заменой; на POSIX — ещё и каталога после неё (сохранность при сбое питания)."""
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".part", delete=False)
    tmp = Path(handle.name)
    try:
        with handle as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        _rename(tmp, path, replace=True)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def staging(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    legacy = target.with_name(target.name + ".new")
    if legacy.is_dir() and not legacy.is_symlink():
        shutil.rmtree(legacy)
    tmp = Path(tempfile.mkdtemp(dir=target.parent, prefix=target.name + ".new."))
    try:
        yield tmp
        replace_dir(tmp, target)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def parser_env() -> dict[str, str]:
    keys = ("PATH", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR")
    return {**{k: os.environ[k] for k in keys if k in os.environ}, "OMP_THREAD_LIMIT": "1"}


def replace_dir(new: Path, target: Path) -> None:
    """Каталог new встаёт на место target. Прежний каталог сначала отодвигается и удаляется последним: каталог не
    переименовать поверх непустого, а удалить прежний заранее — значит остаться без него, если new не встанет."""
    old = target.with_name(f"{target.name}.old.{uuid.uuid4().hex}")
    if not target.exists():
        old_name = re.compile(re.escape(target.name) + r"\.old(?:\.[0-9a-f]{32})?")
        backups = [p for p in target.parent.iterdir() if old_name.fullmatch(p.name)
                   and p.is_dir() and not p.is_symlink()]
        if backups:
            _rename(max(backups, key=lambda p: p.stat().st_mtime), target)
    if target.exists():
        _rename(target, old)
    try:
        _rename(new, target)
    except OSError:
        if old.exists() and not target.exists():
            _rename(old, target)
        raise
    if old.exists():
        shutil.rmtree(old)


def _rename(src: Path, dst: Path, *, replace: bool = False) -> None:
    """На Windows файл или каталог ненадолго блокирует антивирус или индексатор (WinError 5)."""
    move = src.replace if replace else src.rename
    for attempt in range(RENAME_ATTEMPTS):
        try:
            move(dst)
            return
        except PermissionError:
            if attempt + 1 == RENAME_ATTEMPTS:
                raise
        time.sleep(RENAME_PAUSE)
