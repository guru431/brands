import sqlite3
from contextlib import closing

from brands import db


def test_shelf_crawl_upgrade_preserves_rows_and_reads_sql_as_sql(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    schema = db.resources.files("brands").joinpath("schema.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(path)) as old:
        old.executescript("BEGIN;\n" + schema.replace(", 'card_error'", ""))
        old.execute("INSERT INTO shelf_crawl VALUES (1, '2026-10-12', 'a', 'juice', '/a', 1, 0, 1, NULL)")
        old.commit()
    schema = schema.replace("shelf_crawl (", "shelf_crawl\n( /* журнал; один обход */")
    (tmp_path / "schema.sql").write_text(schema, encoding="utf-8")
    monkeypatch.setattr(db.resources, "files", lambda package: tmp_path)
    with closing(db.connect(path)) as migrated:
        assert migrated.execute("SELECT shop FROM shelf_crawl").fetchone()[0] == "a"
        migrated.execute("UPDATE shelf_crawl SET complete = 0, reason = 'card_error'")
        assert migrated.execute("PRAGMA index_list(shelf_crawl)").fetchone()["name"] == "shelf_crawl_category"


def test_history_upgrade_and_future_version(tmp_path):
    import pytest
    from brands import migrations

    path = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(path)) as old:
        old.executescript("CREATE TABLE recheck(edge_key TEXT PRIMARY KEY, requested_at TEXT, done_at TEXT, result TEXT);"
                          "INSERT INTO recheck VALUES ('e','a','b','refuted'),('pending','a',NULL,NULL);")
    for _ in range(2):
        with closing(db.connect(path)) as con:
            assert migrations.version(con) == migrations.VERSION
            assert [tuple(r) for r in con.execute("SELECT edge_key, result FROM recheck_history")] == [("e", "refuted")]
    with closing(sqlite3.connect(path)) as newer:
        newer.execute("PRAGMA user_version=9999")
    with pytest.raises(sqlite3.DatabaseError):
        db.connect(path)


def test_commit_error_rolls_back(con):
    import pytest

    with pytest.raises(sqlite3.IntegrityError), db.tx(con):
        con.execute("PRAGMA defer_foreign_keys=ON")
        con.execute("INSERT INTO brand_alias VALUES ('alias','missing')")
    assert not con.in_transaction
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 60000


def test_check_db_reports_a_pre_migration_snapshot_without_modifying_it(tmp_path, settings):
    from brands import health, migrations

    path = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE brand(id TEXT)")
    with closing(db.read_only(path)) as con:
        assert health.check_db(con, settings) == {"schema_actual": 0, "schema_required": migrations.VERSION}
        assert con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 1
