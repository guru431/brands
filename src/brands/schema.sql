-- Схема «Кто владеет». Физлица не хранятся: ИНН в org и tm_registry — только 10-значный (12 знаков — ИНН физлица);
-- что это цифры, проверяют store.ru_org_id и разборщики источников, CHECK ниже сверяет одну длину.
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS source (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('registry', 'company_report', 'press', 'retailer')),
    publisher TEXT NOT NULL,
    published_at TEXT,
    retrieved_at TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    archive_url TEXT,
    link_status TEXT NOT NULL DEFAULT 'ok' CHECK (link_status IN ('ok', 'dead', 'archived')),
    UNIQUE (url, content_sha256)
);

CREATE TABLE IF NOT EXISTS org (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_en TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('ru', 'foreign')),
    country TEXT,
    country_raw TEXT,
    inn TEXT CHECK (inn IS NULL OR length(inn) = 10),
    ogrn TEXT,
    lei TEXT,
    reg_no TEXT,
    opf_code TEXT,
    okved TEXT,
    website TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'liquidated')),
    owners_checked_at TEXT,
    gaps_checked_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_observation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL UNIQUE REFERENCES source(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS org_inn ON org(inn);
CREATE INDEX IF NOT EXISTS org_lei ON org(lei);
CREATE TABLE IF NOT EXISTS org_card (
    org_id TEXT PRIMARY KEY REFERENCES org(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS category (id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT);

CREATE TABLE IF NOT EXISTS brand (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    norm TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'maker' CHECK (kind IN ('maker', 'private_label')),
    tm_checked_at TEXT, -- резерв для совместимости
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS brand_alias (
    alias_norm TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL REFERENCES brand(id)
);
CREATE TABLE IF NOT EXISTS brand_category (
    brand_id TEXT NOT NULL REFERENCES brand(id),
    category_id TEXT NOT NULL REFERENCES category(id),
    PRIMARY KEY (brand_id, category_id)
);

CREATE TABLE IF NOT EXISTS shelf_item (
    retailer TEXT NOT NULL,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    brand_raw TEXT NOT NULL,
    manufacturer_raw TEXT,
    manufacturer_norm TEXT,
    category_id TEXT NOT NULL REFERENCES category(id),
    url TEXT NOT NULL,
    source_id INTEGER NOT NULL REFERENCES source(id),
    brand_id TEXT NOT NULL REFERENCES brand(id),
    observed_at TEXT NOT NULL,
    PRIMARY KEY (retailer, sku)
);

-- Итоги обхода полки (шаг shelf): строка на магазин и раздел каталога «Магнита» за прогон, только числа — без
-- товаров и без людей. run_at — начало прогона, общее у его строк. Полный обход (complete = 1) дочитан до страницы без
-- новых товаров; иначе reason: first_page_error — первая страница не открылась, page_error — не открылась следующая,
-- shop_mismatch — каталог другого магазина, max_pages — страницы кончились раньше товаров. Строки не удаляются.
CREATE TABLE IF NOT EXISTS shelf_crawl (
    id INTEGER PRIMARY KEY,
    run_at TEXT NOT NULL,
    shop TEXT NOT NULL,
    category_id TEXT NOT NULL,
    path TEXT NOT NULL,
    pages INTEGER NOT NULL,
    products INTEGER NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    reason TEXT CHECK (reason IS NULL OR reason IN (
        'first_page_error', 'page_error', 'shop_mismatch', 'max_pages', 'card_error', 'category_format'
    )),
    CHECK ((complete = 1) = (reason IS NULL))
);
CREATE INDEX IF NOT EXISTS shelf_crawl_category ON shelf_crawl(category_id, run_at);

CREATE TABLE IF NOT EXISTS manufacturer_name (
    name_norm TEXT PRIMARY KEY,
    raw_name TEXT NOT NULL,
    org_id TEXT REFERENCES org(id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'resolved', 'unresolved')),
    method TEXT CHECK (method IS NULL OR method IN ('parser', 'llm')),
    confidence REAL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS manufacturer_inferred (
    claim_id INTEGER PRIMARY KEY REFERENCES claim(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS declaration_release (
    source_id INTEGER PRIMARY KEY REFERENCES source(id),
    archive TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS declaration_support (
    brand_id TEXT NOT NULL, name_norm TEXT NOT NULL, origin TEXT NOT NULL, number TEXT NOT NULL,
    PRIMARY KEY (brand_id, name_norm, origin, number)
);
CREATE TABLE IF NOT EXISTS declaration_transfer (
    brand_id TEXT NOT NULL REFERENCES brand(id) ON DELETE CASCADE,
    name_norm TEXT NOT NULL,
    origin TEXT NOT NULL REFERENCES brand(id) ON DELETE CASCADE,
    section TEXT NOT NULL,
    decl_no TEXT NOT NULL,
    source_id INTEGER NOT NULL REFERENCES source(id),
    roles TEXT NOT NULL,
    PRIMARY KEY (brand_id, name_norm)
);
CREATE TABLE IF NOT EXISTS declaration_match (
    brand_id TEXT NOT NULL REFERENCES brand(id) ON DELETE CASCADE,
    name_norm TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('exact', 'skeleton')),
    PRIMARY KEY (brand_id, name_norm)
);

CREATE TABLE IF NOT EXISTS tm_registry (
    reg_no TEXT PRIMARY KEY,
    reg_date TEXT,
    expiry_date TEXT,
    holder_name TEXT,
    holder_country TEXT,
    holder_ogrn TEXT,
    holder_inn TEXT CHECK (holder_inn IS NULL OR length(holder_inn) = 10),
    holder_is_person INTEGER NOT NULL DEFAULT 0,
    actual INTEGER NOT NULL,
    card_url TEXT NOT NULL,
    dataset_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tm_holder_inn ON tm_registry(holder_inn);

CREATE TABLE IF NOT EXISTS claim (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN
        ('uses_trademark', 'holder', 'manufacturer', 'owner', 'sold_in', 'chain_end')),
    object TEXT NOT NULL,
    share_exact REAL,
    share_min REAL, -- границы доли зарезервированы для совместимости
    share_max REAL,
    valid_from TEXT,
    valid_to TEXT,
    source_id INTEGER NOT NULL REFERENCES source(id),
    method TEXT NOT NULL CHECK (method IN ('parser', 'llm')),
    quote TEXT,
    confidence REAL,
    observed_at TEXT NOT NULL,
    UNIQUE (subject, relation, object, source_id)
);
CREATE INDEX IF NOT EXISTS claim_subject ON claim(subject, relation);
CREATE INDEX IF NOT EXISTS claim_object ON claim(object, relation);
CREATE TABLE IF NOT EXISTS page_withdrawal (
    subject TEXT NOT NULL,
    object TEXT NOT NULL,
    source_id INTEGER NOT NULL REFERENCES source(id),
    valid_from TEXT,
    PRIMARY KEY (subject, object, source_id)
);
CREATE TABLE IF NOT EXISTS owner_page_version (
    org_id TEXT NOT NULL REFERENCES org(id),
    url TEXT NOT NULL,
    sha TEXT NOT NULL,
    empty INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (org_id, url)
);
CREATE TABLE IF NOT EXISTS declaration_role (
    brand_id TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    number TEXT NOT NULL,
    source_id INTEGER NOT NULL REFERENCES source(id),
    role TEXT NOT NULL,
    PRIMARY KEY (brand_id, name_norm, number, source_id, role)
);

CREATE TABLE IF NOT EXISTS build (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'held')),
    stats TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS published_edge (
    build_id INTEGER NOT NULL REFERENCES build(id),
    subject TEXT NOT NULL,
    relation TEXT NOT NULL,
    object TEXT NOT NULL,
    share_exact REAL,
    share_min REAL, -- границы доли зарезервированы для совместимости
    share_max REAL,
    valid_from TEXT,
    level TEXT NOT NULL CHECK (level IN ('registry', 'company_report', 'press', 'unconfirmed')),
    source_ids TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (build_id, subject, relation, object)
);
CREATE TABLE IF NOT EXISTS top_owner (
    build_id INTEGER NOT NULL REFERENCES build(id),
    brand_id TEXT NOT NULL,
    start_kind TEXT NOT NULL CHECK (start_kind IN ('trademark', 'manufacturer', 'none')),
    tops TEXT NOT NULL,
    PRIMARY KEY (build_id, brand_id)
);
CREATE TABLE IF NOT EXISTS change_log (
    id INTEGER PRIMARY KEY,
    build_id INTEGER NOT NULL REFERENCES build(id),
    entity TEXT NOT NULL,
    change TEXT NOT NULL CHECK (change IN ('added', 'removed', 'changed')),
    before TEXT,
    after TEXT
);
-- Перепроверки утверждений (шаг recheck, план 2б): строки только добавляются; refuted в последней строке —
-- утверждение не публикуется.
CREATE TABLE IF NOT EXISTS claim_check (
    id INTEGER PRIMARY KEY,
    claim_id INTEGER NOT NULL REFERENCES claim(id),
    checked_at TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('confirmed', 'refuted', 'unavailable')),
    detail TEXT
);
CREATE INDEX IF NOT EXISTS claim_check_claim ON claim_check(claim_id, id);
-- Жалобы с сайта (шаг reports): только звено, категория и даты — пояснение уходит владельцу в Telegram и при настройке в Matrix, не сюда.
CREATE TABLE IF NOT EXISTS report (
    id INTEGER PRIMARY KEY,
    edge_id TEXT NOT NULL,
    edge_key TEXT,
    what TEXT NOT NULL CHECK (what IN ('owner', 'share', 'ended', 'renamed', 'other')),
    received_at TEXT NOT NULL,
    pulled_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'stale'))
);
-- Квитанции обработанных файлов: COMMIT и удаление inbox не атомарны. Имя не содержит пояснения посетителя.
CREATE TABLE IF NOT EXISTS report_file (
    name TEXT PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES report(id)
);
-- Очередь срочной перепроверки звеньев (шаг recheck); новая жалоба на проверенное звено ставит его снова.
CREATE TABLE IF NOT EXISTS recheck (
    edge_key TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL,
    done_at TEXT,
    result TEXT CHECK (result IS NULL OR result IN ('confirmed', 'refuted', 'unavailable'))
);
CREATE TABLE IF NOT EXISTS brand_merge (
    old_id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL REFERENCES brand(id)
);
CREATE TABLE IF NOT EXISTS recheck_history (
    id INTEGER PRIMARY KEY,
    edge_key TEXT NOT NULL,
    done_at TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS recheck_history_date ON recheck_history(done_at);
CREATE TABLE IF NOT EXISTS recheck_notice (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    edge_key TEXT NOT NULL,
    corrected INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recheck_notice_sent (
    notice_id INTEGER NOT NULL REFERENCES recheck_notice(id) ON DELETE CASCADE,
    channel TEXT NOT NULL CHECK (channel IN ('matrix', 'telegram')),
    PRIMARY KEY (notice_id, channel)
);
CREATE TABLE IF NOT EXISTS recheck_publication (
    id INTEGER PRIMARY KEY,
    edge_key TEXT NOT NULL,
    corrected INTEGER NOT NULL,
    received_at TEXT NOT NULL,
    published_build INTEGER REFERENCES build(id),
    published_at TEXT
);
CREATE TABLE IF NOT EXISTS step_run (
    id INTEGER PRIMARY KEY,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT CHECK (status IS NULL OR status IN ('ok', 'partial', 'failed')),
    message TEXT
);
-- Пояснения ГИР БО (шаг girbo, этап 2Б): когда юрлицо проверено, какой годовой отчёт прочитан (период и id
-- корректировки) и итог последней проверки. failures — сбоев чтения подряд, error — последний из них; checked_at
-- пуст, пока были только сбои. Отдельная таблица, а не столбцы org: CREATE TABLE IF NOT EXISTS добавит
-- её и в боевую базу.
CREATE TABLE IF NOT EXISTS girbo_check (
    org_id TEXT PRIMARY KEY REFERENCES org(id),
    checked_at TEXT,
    period TEXT,
    correction_id TEXT,
    outcome TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
-- Сверка пары «бренд + производитель с этикетки» с реестром деклараций Росаккредитации (шаг declarations, месячный).
-- outcome — исход последней сверки, inn / foreign_name — юрлицо, которое реестр называет у пары; decl_no и source_id —
-- самая свежая декларация бренда с этим юрлицом. org_id — юрлицо в базе: у confirmed — прежнее, у остальных его
-- заводит manufacturers по выписке ЕГРЮЛ или записи GLEIF; rejected — почему завести не вышло (rejected_at — когда).
CREATE TABLE IF NOT EXISTS maker_check (
    brand_id TEXT NOT NULL REFERENCES brand(id),
    name_norm TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN
        ('confirmed', 'replaced', 'removed', 'new', 'new_section', 'foreign', 'none')),
    inn TEXT CHECK (inn IS NULL OR length(inn) = 10),
    foreign_name TEXT,
    decl_no TEXT,
    source_id INTEGER REFERENCES source(id),
    org_id TEXT REFERENCES org(id),
    rejected TEXT,
    rejected_at TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (brand_id, name_norm)
);
-- Итог последнего чтения страницы из config/owner-pages.toml (шаг gaps) — для очереди ручного пополнения
-- (owner-pages-queue). detail — адрес и причина ошибки или числа утверждений, у LLM — только тип исключения; текста
-- страницы и ответа модели здесь нет. truncated — LLM видела только начало текста.
CREATE TABLE IF NOT EXISTS owner_page_check (
    org_id TEXT NOT NULL REFERENCES org(id),
    url TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN
        ('claims', 'no_claims', 'blocked', 'error', 'unmentioned', 'llm_error', 'text_from')),
    detail TEXT,
    truncated INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (org_id, url)
);
