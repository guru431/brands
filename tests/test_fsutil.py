from pathlib import Path
from types import SimpleNamespace

import pytest

from brands import fsutil


def test_write_atomic_syncs_content_before_replace_and_directory_after(tmp_path, monkeypatch):
    path = tmp_path / "problems.json"
    path.write_bytes(b"previous")
    parts = lambda: list(tmp_path.glob("*.part"))
    events = []
    replace = Path.replace

    def sync(fd):
        if fd == -1:
            assert path.read_bytes() == b"next" and not parts()
            events.append("directory")
        else:
            assert path.read_bytes() == b"previous" and parts()[0].read_bytes() == b"next"
            events.append("content")

    def rename(self, target):
        events.append("replace")
        return replace(self, target)

    monkeypatch.setattr(fsutil, "os", SimpleNamespace(name="posix", O_RDONLY=0,
                        fsync=sync, open=lambda *args: -1, close=lambda fd: events.append("close")), raising=False)
    monkeypatch.setattr(Path, "replace", rename)
    fsutil.write_atomic(path, b"next")
    assert events == ["content", "replace", "directory", "close"]


def test_write_atomic_retries_replacing_a_locked_file(tmp_path, monkeypatch):
    path = tmp_path / "problems.json"
    path.write_bytes(b"previous")
    replace = Path.replace
    attempts = []

    def locked_once(self, target):
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("файл занят")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", locked_once)
    monkeypatch.setattr(fsutil, "RENAME_PAUSE", 0)
    fsutil.write_atomic(path, b"next")
    assert attempts == [path, path] and path.read_bytes() == b"next"
    assert list(tmp_path.iterdir()) == [path]


def test_write_atomic_failed_sync_keeps_previous_and_removes_part(tmp_path, monkeypatch):
    path = tmp_path / "problems.json"
    path.write_bytes(b"previous")

    def fail(fd):
        raise OSError("disk error")

    monkeypatch.setattr(fsutil, "os", SimpleNamespace(fsync=fail), raising=False)
    with pytest.raises(OSError, match="disk error"):
        fsutil.write_atomic(path, b"next")
    assert path.read_bytes() == b"previous"
    assert not path.with_name(path.name + ".part").exists()


def test_replace_dir_keeps_the_previous_when_the_new_one_cannot_take_its_place(tmp_path, monkeypatch):
    # прежняя выгрузка (сайт) не удаляется, пока новая не встала на место: сбой переименования её возвращает
    out, new = tmp_path / "export", tmp_path / "export.new"
    for path, text in ((out, "prev"), (new, "next")):
        path.mkdir()
        (path / "meta.json").write_text(text, encoding="utf-8")
    real = Path.rename

    def rename(self, target):
        if self == new:
            raise PermissionError("каталог занят")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(fsutil, "RENAME_PAUSE", 0)
    with pytest.raises(PermissionError):
        fsutil.replace_dir(new, out)
    assert (out / "meta.json").read_text(encoding="utf-8") == "prev"


def test_replace_dir_waits_out_a_briefly_held_directory(tmp_path, monkeypatch):
    # Windows: только что записанные файлы ненадолго держит антивирус или индексатор — переименование падает с
    # Временный WinError 5 проходит после повторной попытки.
    out, new = tmp_path / "site", tmp_path / "site.new"
    for path, text in ((out, "prev"), (new, "next")):
        path.mkdir()
        (path / "index.html").write_text(text, encoding="utf-8")
    real, refused = Path.rename, []

    def rename(self, target):
        if self == new and len(refused) < 2:
            refused.append(self)
            raise PermissionError("[WinError 5] Access is denied")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(fsutil, "RENAME_PAUSE", 0)
    fsutil.replace_dir(new, out)
    assert (out / "index.html").read_text(encoding="utf-8") == "next" and len(refused) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["site"]


def test_replace_dir_swaps_and_leaves_nothing_behind(tmp_path):
    out, new = tmp_path / "export", tmp_path / "export.new"
    for path, text in ((out, "prev"), (new, "next")):
        path.mkdir()
        (path / "meta.json").write_text(text, encoding="utf-8")
    fsutil.replace_dir(new, out)
    assert (out / "meta.json").read_text(encoding="utf-8") == "next"
    assert [p.name for p in tmp_path.iterdir()] == ["export"]
