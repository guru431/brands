"""Диагностика локального конвейера. Только close_stale изменяет журнал."""
from brands import clock, migrations, problems, store
from brands.db import tx

STALE_HOURS = 13


def check_db(con, settings) -> dict[str, int]:
    errors = {}
    actual = migrations.version(con)
    if actual != migrations.VERSION:
        return {"schema_actual": actual, "schema_required": migrations.VERSION}
    required = {"brand", "org", "tm_registry", "source", "claim", "maker_check", "declaration_transfer", "declaration_match",
                "declaration_role", "manufacturer_inferred", "recheck", "shelf_item", "brand_category"}
    missing = required - {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if missing:
        return {f"missing_table:{name}": 1 for name in sorted(missing)}

    def count(name, query):
        n = con.execute("SELECT COUNT(*) FROM (" + query + ")").fetchone()[0]
        if n:
            errors[name] = n

    count("foreign_keys", "SELECT * FROM pragma_foreign_key_check")
    for field in ("subject", "object"):
        for kind, table, column in (("org", "org", "id"), ("brand", "brand", "id"), ("tm", "tm_registry", "reg_no")):
            count(f"{field}_{kind}", f"SELECT 1 FROM claim c WHERE {field} LIKE '{kind}:%' AND NOT EXISTS "
                  f"(SELECT 1 FROM {table} t WHERE t.{column} = substr(c.{field}, {len(kind)+2}))")
    count("self_owner", "SELECT 1 FROM claim WHERE relation='owner' AND subject=object")
    count("transfer", "SELECT 1 FROM declaration_transfer d LEFT JOIN maker_check k USING(brand_id,name_norm) "
          "WHERE k.outcome IS NOT 'new_section' OR d.brand_id = d.origin OR NOT EXISTS "
          "(SELECT 1 FROM maker_check m WHERE m.brand_id=d.origin AND m.name_norm=d.name_norm AND m.inn=k.inn "
          "AND m.outcome IN ('confirmed','replaced','new'))")
    count("missing_transfer", "SELECT 1 FROM maker_check k LEFT JOIN declaration_transfer d USING(brand_id,name_norm) "
          "WHERE k.outcome='new_section' AND d.origin IS NULL")
    count("match", "SELECT 1 FROM declaration_match d LEFT JOIN maker_check k USING(brand_id,name_norm) "
          "WHERE k.outcome IS NULL OR k.outcome NOT IN ('confirmed','replaced','new','foreign')")
    count("role", "SELECT 1 FROM declaration_role d LEFT JOIN maker_check k USING(brand_id,name_norm) "
          "WHERE k.source_id IS NOT d.source_id OR k.decl_no IS NOT d.number")
    # Метка относится к версии карточки. После новой сверки она по-прежнему нужна
    # makers.legacy_links, иначе снятый перенос станет самостоятельным основанием.
    count("inferred", "SELECT 1 FROM manufacturer_inferred i JOIN claim c ON c.id=i.claim_id "
          "JOIN source s ON s.id=c.source_id WHERE c.relation != 'manufacturer' OR s.kind != 'retailer' "
          "OR c.subject NOT LIKE 'brand:%' OR c.object NOT LIKE 'org:%'")
    count("recheck", "SELECT 1 FROM recheck r WHERE r.done_at IS NULL AND NOT EXISTS "
          "(SELECT 1 FROM claim c WHERE c.subject || '|' || c.relation || '|' || c.object = r.edge_key)")
    for table in ("shelf_item", "brand_category"):
        bad = sum(n for cat, n in con.execute(f"SELECT category_id, COUNT(*) FROM {table} GROUP BY category_id")
                  if cat not in settings.categories)
        if bad:
            errors[table + "_categories"] = bad
    return errors


def status(con, settings):
    build = con.execute("SELECT id, created_at, status FROM build ORDER BY id DESC LIMIT 1").fetchone()
    runs = con.execute("SELECT id, step, started_at, finished_at, status FROM step_run "
                       "WHERE id IN (SELECT MAX(id) FROM step_run GROUP BY step) OR status IS NULL ORDER BY id DESC")
    return {"schema_actual": migrations.version(con), "schema_required": migrations.VERSION,
            "problems": problems.load(settings), "build": dict(build) if build else None,
            "steps": [dict(row) for row in runs],
            **{key: store.meta_get(con, key) for key in ("published_site_build", "published_site_at", "backup_verified_at")}}


def close_stale(con):
    with tx(con):
        return con.execute("UPDATE step_run SET status='partial', finished_at=?, message=? "
                           "WHERE status IS NULL AND started_at < ?",
                           (clock.now_iso(), '{"aborted":true}', clock.days_ago_iso(STALE_HOURS / 24))).rowcount
