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
