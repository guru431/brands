"""Шаг declarations (месячный цикл): выпуски реестра деклараций Росаккредитации → зеркало, затем сверка пар «бренд +
производитель с этикетки» с юрлицами деклараций бренда (спецификация 2026-10-21-brands-declarations)."""
from __future__ import annotations

import sqlite3
import subprocess

from brands import store
from brands.db import tx
from brands.http import FetchError
from brands.sources import fsa


def update(con: sqlite3.Connection, dcon: sqlite3.Connection, http, settings) -> dict:
    """Выпуски, которых ещё нет в зеркале. Оборванный или нечитаемый выпуск пропускается до следующего запуска;
    архив удаляется сразу после чтения — в нём ФИО предпринимателей."""
    fsa.require_7z()
    passport = http.get(fsa.PASSPORT_URL)
    if passport.status != 200:
        raise FetchError(f"паспорт набора деклараций: HTTP {passport.status}")
    counts = {"archives_new": 0, "archives_failed": 0, "periods_loaded": 0, "rows": 0}
    loaded = fsa.loaded_archives(dcon)
    for name in fsa.archive_names(passport.text()):
        if name in loaded:
            continue
        path = settings.cache_dir / "fsa" / name
        try:
            http.download(fsa.PASSPORT_URL + name, path)
            newest: dict[str, fsa.Member] = {}  # период → самый новый файл (ноябрь 2022 лежит в архиве дважды)
            for m in fsa.members(path):
                if m.period not in newest or m.modified > newest[m.period].modified:
                    newest[m.period] = m
            for m in sorted(newest.values(), key=lambda m: m.period):
                with fsa.open_member(path, m.name) as fh:
                    written = fsa.load_member(dcon, name, m, fsa.parse_rows(fh))
                counts["periods_loaded"] += bool(written)
                counts["rows"] += written
        except (FetchError, subprocess.CalledProcessError, RuntimeError):
            counts["archives_failed"] += 1
            continue
        finally:
            path.unlink(missing_ok=True)
        with tx(con):
            source_id = store.add_source(con, url=fsa.PASSPORT_URL, kind="registry", publisher=fsa.PUBLISHER,
                                         content=name.encode(), published_at=fsa.archive_date(name))
        fsa.add_archive(dcon, name, source_id)
        counts["archives_new"] += 1
    return counts
