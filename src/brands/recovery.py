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

from brands import clock, config, db, export, owner_pages, resolve
from brands.site import build, publish
from brands.steps.reports import _parse, queue_lock

REQUIRED_TABLES = frozenset({"brand", "brand_alias", "brand_category", "build", "category", "claim", "claim_check",
                             "maker_check", "manufacturer_name", "org", "org_card", "published_edge", "recheck",
                             "recheck_notice", "report", "report_file", "shelf_item", "source", "top_owner",
                             "tm_registry"})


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
    release = config.load(snapshot / "config" / "brands.toml", require_remote=False)
    owner_config = snapshot / "config" / "owner-pages.toml"
    if not owner_config.is_file():
        raise FileNotFoundError("в резервной копии нет config/owner-pages.toml")
    owner_pages.load(owner_config)
    primary = snapshot / "data" / "brands.sqlite"
    original_queue = snapshot / "data" / "reports"
    if manifest["queue"] != _queue_inventory(original_queue):
        raise ValueError("очередь жалоб не совпадает с паспортом копии")
    for name in ("config/brands.toml", "config/owner-pages.toml", "data/brands.sqlite"):
        if "files" in manifest and _digest(snapshot / name) != manifest["files"].get(name):
            raise ValueError(f"{name}: контрольная сумма не совпадает с паспортом")
    with tempfile.TemporaryDirectory(prefix="brands-restore-") as directory:
        target = Path(directory)
        shutil.copytree(original_queue, target / "reports")
        for f in (target / "reports" / "inbox").iterdir():
            if f.suffix != ".json":
                raise ValueError(f"{f.name}: неподдерживаемый файл входящей очереди")
            _parse(f)
        outbox = target / "reports" / "outbox"
        for item in outbox.iterdir():
            if item.suffix == ".txt":
                if not item.read_text(encoding="utf-8").strip():
                    raise ValueError(f"{item.name}: пустое сообщение")
            elif (item.suffix not in (".telegram", ".matrix") or item.stat().st_size
                  or not item.with_suffix(".txt").is_file()):
                raise ValueError(f"{item.name}: непригодная квитанция очереди")
        local = target / "brands.sqlite"
        shutil.copyfile(primary, local)
        wal = primary.with_name(primary.name + "-wal")
        # capture делает SQLite backup и сохраняет хеш самодостаточного файла.
        # Только старые снимки без списка files могли состоять из пары базы и WAL.
        if "files" not in manifest and wal.is_file():
            shutil.copyfile(wal, local.with_name(local.name + "-wal"))
        with closing(sqlite3.connect(local)) as con:
            missing = REQUIRED_TABLES - {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if missing:
                raise ValueError(f"в копии SQLite нет таблиц: {', '.join(sorted(missing))}")
            if [r[0] for r in con.execute("PRAGMA integrity_check")] != ["ok"] or con.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("копия SQLite не прошла проверку целостности")
        with closing(db.connect(local)) as con:
            accepted = resolve.latest_ok_build(con)
            if accepted != manifest["build_id"]:
                raise ValueError("последняя принятая сборка не совпадает с паспортом копии")
            pending = con.execute("SELECT COUNT(*) FROM recheck WHERE done_at IS NULL").fetchone()[0]
            if manifest.get("pending_rechecks", pending) != pending:
                raise ValueError("очередь перепроверок не совпадает с паспортом копии")
            site = replace(release.site, out_dir=target / "site", publish_target="", reports_source="")
            settings = replace(release, site=site, db_path=target / "brands.sqlite", export_dir=target / "export",
                               owner_pages_path=snapshot / "config" / "owner-pages.toml", reports_dir=target / "reports")
            export.run(con, settings)
            pages = build.build(settings.export_dir, site)["pages"]
            publish.verify(site)
    return {"build": accepted, "captured_at": when.isoformat(), "checked_at": clock.now_iso(),
            "age_seconds": round((clock.now() - when).total_seconds()), "pages": pages, "pending_rechecks": pending,
            "queue_files": len(manifest["queue"])}


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def capture(snapshot: Path, settings, config_path: Path) -> dict:
    """Снимок штатной базы, конфигурации и очереди. Паспорт записывается последним."""
    snapshot.mkdir(mode=0o700, parents=True, exist_ok=False)
    (snapshot / "data").mkdir()
    (snapshot / "config").mkdir()
    primary = snapshot / "data" / "brands.sqlite"
    shutil.copyfile(config_path, snapshot / "config" / "brands.toml")
    shutil.copyfile(settings.owner_pages_path, snapshot / "config" / "owner-pages.toml")
    queue = snapshot / "data" / "reports"
    with queue_lock(settings.reports_dir):
        uri = settings.db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as original, closing(sqlite3.connect(primary)) as copy:
            original.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
            accepted = resolve.latest_ok_build(copy)
            pending = copy.execute("SELECT COUNT(*) FROM recheck WHERE done_at IS NULL").fetchone()[0]
        for part in ("inbox", "outbox"):
            source = settings.reports_dir / part
            destination = queue / part
            destination.mkdir(parents=True)
            if source.is_dir():
                for item in source.iterdir():
                    if not item.name.startswith(".") and item.is_file() and not item.is_symlink():
                        shutil.copyfile(item, destination / item.name)
    if accepted is None:
        raise ValueError("в базе ещё нет принятой сборки")
    revision = hashlib.sha256()
    code = Path(__file__).parent
    for path in sorted(code.rglob("*")):
        if path.is_file() and path.suffix not in (".pyc", ".pyo"):
            revision.update(path.relative_to(code).as_posix().encode() + b"\0" + bytes.fromhex(_digest(path)))
    names = ("config/brands.toml", "config/owner-pages.toml", "data/brands.sqlite")
    manifest = {"captured_at": clock.now_iso(), "build_id": accepted, "pending_rechecks": pending,
                "code_sha256": revision.hexdigest(), "queue": _queue_inventory(queue),
                "files": {name: _digest(snapshot / name) for name in names}}
    (snapshot / "backup.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def rotate(settings, config_path: Path, keep: int = 7) -> dict:
    """Ротация касается только успешно проверенных автоматических снимков."""
    import uuid

    root = settings.db_path.parent / "backups"
    root.mkdir(mode=0o700, exist_ok=True)
    name = "auto-" + clock.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    with tempfile.TemporaryDirectory(dir=root, prefix=".capture-") as work:
        snapshot = Path(work) / name
        capture(snapshot, settings, config_path)
        result = check(snapshot)
        (snapshot / ".verified").write_text(result["checked_at"], encoding="ascii")
        snapshot.rename(root / name)
    previous = sorted((p for p in root.glob("auto-????????T??????-????????") if p.name != name
                       and not p.is_symlink() and (p / ".verified").is_file() and (p / "backup.json").is_file()),
                      reverse=True)
    for old in previous[max(0, keep - 1):]:
        shutil.rmtree(old)
    return result
