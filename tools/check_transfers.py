"""Пробная сверка пропущенных переносов по локальному зеркалу. Обе исходные базы только для чтения."""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from brands import config, db, health
from brands.steps import declarations


def rehearse(settings):
    with tempfile.TemporaryDirectory(prefix="brands-transfers-") as directory:
        copy = Path(directory) / "brands.sqlite"
        with closing(db.read_only(settings.db_path)) as source, closing(sqlite3.connect(copy)) as target:
            source.backup(target)
        with closing(db.connect(copy)) as con, closing(db.read_only(settings.declarations_path)) as mirror:
            con.execute("CREATE TEMP TABLE missing AS SELECT k.brand_id, k.name_norm, k.inn, k.checked_at "
                        "FROM maker_check k LEFT JOIN declaration_transfer t USING(brand_id,name_norm) "
                        "WHERE k.outcome='new_section' AND t.origin IS NULL")
            before = health.check_db(con, settings)
            with db.tx(mirror, immediate=False):
                if not mirror.execute("SELECT 1 FROM decl_file LIMIT 1").fetchone() or mirror.execute(
                        "SELECT archive FROM decl_file EXCEPT SELECT name FROM decl_archive").fetchone():
                    raise ValueError("пустое зеркало или не завершена загрузка выпуска")
                # До появления таблицы отзывов в зеркале их не учитывали. Временная
                # таблица видна только этому соединению, результат предварительный.
                revocations = bool(mirror.execute("PRAGMA table_info(decl_revoked)").fetchall())
                if not revocations:
                    mirror.execute("CREATE TEMP TABLE decl_revoked(number TEXT)")
                declarations.check(con, mirror, settings)
            return {
                "before": before,
                "checked_at": dict(con.execute("SELECT checked_at, COUNT(*) FROM missing GROUP BY checked_at")),
                "revocations_available": revocations,
                "outcomes": dict(con.execute(
                    "SELECT COALESCE(k.outcome,'absent'), COUNT(*) FROM missing m "
                    "LEFT JOIN maker_check k USING(brand_id,name_norm) GROUP BY 1")),
                "restored_same_inn": con.execute(
                    "SELECT COUNT(*) FROM missing m JOIN maker_check k USING(brand_id,name_norm) "
                    "JOIN declaration_transfer t USING(brand_id,name_norm) WHERE k.inn=m.inn AND k.outcome='new_section'"
                ).fetchone()[0],
                "after": health.check_db(con, settings),
            }


if __name__ == "__main__":
    result = rehearse(config.load(require_remote=False))
    print(json.dumps(result, indent=2))
    changed = result["restored_same_inn"] != sum(result["checked_at"].values())
    raise SystemExit(int(bool(result["after"]) or changed or not result["revocations_available"]))
