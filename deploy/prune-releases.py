"""Ротация под .deploy.lock. Процессы run.sh держат общую блокировку каталога."""
import fcntl
import os
import re
import shutil
import sys
from pathlib import Path


def commands():
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            yield path.read_bytes()
        except FileNotFoundError:
            continue


def prune(dest: Path, previous: str):
    root = dest / ".releases"
    protected = {(dest / "current").resolve(), (dest / previous).resolve()}
    active = set()
    for line in (dest / "data/deploy-history.tsv").read_text().splitlines():
        fields = line.split("\t")
        if len(fields) >= 4 and fields[3] == "active":
            active.add(fields[1])
    releases = [p for p in root.iterdir() if p.name in active and re.fullmatch(r"[a-f0-9]{7,40}\.[A-Za-z0-9]{8}", p.name)
                and p.is_dir() and not p.is_symlink()]
    for path in sorted(releases, key=lambda p: p.stat().st_mtime, reverse=True)[5:]:
        if path.resolve() in protected or not Path("/proc/self/cmdline").is_file():
            continue
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_NB | fcntl.LOCK_EX)
            except BlockingIOError:
                continue
            # Старые run.sh без блокировки каталога запускали Python по абсолютному пути выпуска.
            if any(path.as_posix().encode() in cmd for cmd in commands()):
                continue
            shutil.rmtree(path)
        finally:
            os.close(fd)


if __name__ == "__main__":
    prune(Path(sys.argv[1]), sys.argv[2])
