import json
import sqlite3
from contextlib import closing

import pytest

from brands import config, recovery
from sitedata import make_export


@pytest.mark.slow
def test_backup_round_trip_leaves_original_snapshot_intact(con, settings, tmp_path):
    make_export(con, settings)
    settings.owner_pages_path.write_text("page = []\n", encoding="utf-8")
    outbox = settings.reports_dir / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "a.txt").write_text("Сообщение для проверки", encoding="utf-8")
    (outbox / "a.matrix").touch()
    snapshot = tmp_path / "snapshot"
    manifest = recovery.capture(snapshot, settings, config.DEFAULT_CONFIG)
    # Штатный снимок уже включает изменения из WAL. Чужой журнал не входит в паспорт.
    wal = snapshot / "data" / "brands.sqlite-wal"
    con.execute("DROP TABLE recheck")
    wal.write_bytes(settings.db_path.with_name(settings.db_path.name + "-wal").read_bytes())
    before = {p.relative_to(snapshot): p.read_bytes() for p in snapshot.rglob("*") if p.is_file()}
    result = recovery.check(snapshot)
    assert result["build"] == manifest["build_id"] and result["pages"] > 0 and result["queue_files"] == 2
    assert {p.relative_to(snapshot): p.read_bytes() for p in snapshot.rglob("*") if p.is_file()} == before

    # Старые паспорта без хешей SQLite тоже должны обнаружить недостающую таблицу до применения схемы.
    wal.unlink()
    manifest.pop("files")
    with closing(sqlite3.connect(snapshot / "data" / "brands.sqlite")) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("DROP TABLE recheck")
        (snapshot / "backup.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="нет таблиц: recheck"):
            recovery.check(snapshot)


@pytest.mark.slow
def test_rotation_keeps_verified_snapshot_and_manual_files(con, settings, tmp_path, monkeypatch):
    make_export(con, settings)
    settings.owner_pages_path.write_text("page = []\n", encoding="utf-8")
    path = tmp_path / "deploy.toml"
    monkeypatch.delenv("BRANDS_SITE_HOST", raising=False)
    path.write_text(config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace('publish_target = ""',
                                                                            'publish_target = "site/"'), encoding="utf-8")
    for _ in range(2):
        result = recovery.rotate(settings, path, keep=1)
        assert result["pages"] > 0
    assert len(list((tmp_path / "backups").glob("auto-*/.verified"))) == 1
