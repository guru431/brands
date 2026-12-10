"""Проверка резервной копии на временной площадке без сети и записи в исходные данные."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from brands import clock, config, db, export, resolve
from brands.site import build, publish
from brands.steps.reports import _parse


def _queue_inventory(queue: Path) -> dict[str, str]:
    result = {}
    for subdir in ("inbox", "outbox"):
        directory = queue / subdir
        if not directory.is_dir():
            raise FileNotFoundError(f"в резервной копии нет очереди {subdir}")
        for path in sorted(directory.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"недопустимый элемент в очереди {subdir}")
            with path.open("rb") as stream:
                result[f"{subdir}/{path.name}"] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def check(snapshot: Path) -> dict:
    manifest = json.loads((snapshot / "backup.json").read_text(encoding="utf-8"))
    when = dt.datetime.fromisoformat(manifest["captured_at"])
    if when.tzinfo is None or when > clock.now():
        raise ValueError("время копии должно содержать часовой пояс и не может быть в будущем")
    release = config.load(snapshot / "config" / "brands.toml")
    primary = snapshot / "data" / "brands.sqlite"
    original_queue = snapshot / "data" / "reports"
    if manifest["queue"] != _queue_inventory(original_queue):
        raise ValueError("очередь жалоб не совпадает с паспортом копии")
    with tempfile.TemporaryDirectory(prefix="brands-restore-") as directory:
        target = Path(directory)
        shutil.copytree(original_queue, target / "reports")
        for f in (target / "reports" / "inbox").glob("*.json"):
            _parse(f)
        uri = primary.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as original, closing(sqlite3.connect(target / "brands.sqlite")) as copy:
            original.backup(copy)
        with closing(db.connect(target / "brands.sqlite")) as con:
            if [r[0] for r in con.execute("PRAGMA integrity_check")] != ["ok"] or con.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("копия SQLite не прошла проверку целостности")
            accepted = resolve.latest_ok_build(con)
            if accepted != manifest["build_id"]:
                raise ValueError("последняя принятая сборка не совпадает с паспортом копии")
            pending = con.execute("SELECT COUNT(*) FROM recheck WHERE done_at IS NULL").fetchone()[0]
            site = replace(release.site, out_dir=target / "site", publish_target="", reports_source="")
            settings = replace(release, site=site, db_path=target / "brands.sqlite", export_dir=target / "export",
                               owner_pages_path=snapshot / "config" / "owner-pages.toml", reports_dir=target / "reports")
            export.run(con, settings)
            pages = build.build(settings.export_dir, site)["pages"]
            publish.verify(site)
    return {"build": accepted, "captured_at": when.isoformat(), "checked_at": clock.now_iso(),
            "age_seconds": round((clock.now() - when).total_seconds()), "pages": pages, "pending_rechecks": pending,
            "queue_files": len(manifest["queue"])}
