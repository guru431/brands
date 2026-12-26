import datetime as dt
import os
import shutil
import tempfile
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from brands import clock, config

FIXED_NOW = dt.datetime(2026, 10, 8, 12, 0, tzinfo=dt.timezone.utc)


def pytest_configure():
    if os.name == "nt" and not shutil.which("7z"):
        tools = Path(os.environ["ProgramFiles"]) / "7-Zip"
        if (tools / "7z.exe").is_file():
            os.environ["PATH"] += os.pathsep + str(tools)
    # Настройка касается процесса тестов и его дочерних процессов.
    if os.name == "nt" and shutil.disk_usage(tempfile.gettempdir()).free < 2 ** 30:
        spare = Path("D:/tmp")
        if spare.is_dir() and os.access(spare, os.W_OK) and shutil.disk_usage(spare).free >= 2 ** 30:
            tempfile.tempdir = os.environ["TEMP"] = os.environ["TMP"] = str(spare)


@pytest.fixture(autouse=True)
def _frozen_env(monkeypatch):
    monkeypatch.setenv("BRANDS_NO_DOTENV", "1")
    for key in ("TG_BOT_TOKEN", "TG_CHAT_ID", "MATRIX_ACCESS_TOKEN", "MATRIX_ROOM_ID", "MATRIX_HOMESERVER"):
        monkeypatch.delenv(key, raising=False)
    clock.set_now(FIXED_NOW)
    yield
    clock.set_now(None)


@pytest.fixture(scope="session")
def _schema_template(tmp_path_factory):
    """Пустая база со схемой, одна на сессию, чтобы не повторять fsync для каждого теста."""
    from brands import db

    path = tmp_path_factory.mktemp("schema") / "template.sqlite"
    db.connect(path).close()
    return path


@pytest.fixture(autouse=True)
def _fast_sqlite(monkeypatch, _schema_template):
    """Базы тестов временные: fsync на каждую фиксацию им не нужен, а новая база — копия шаблона со схемой
    (боевой db.connect не меняется)."""
    from brands import db

    real = db.connect

    def connect(path):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_schema_template, path)
        connection = real(path)
        connection.execute("PRAGMA synchronous = OFF")
        return connection
    monkeypatch.setattr(db, "connect", connect)


@pytest.fixture(scope="session")
def _base_settings():
    """Разбираем общий TOML один раз. Вызовы config.load() в CLI и тестах конфигурации остаются настоящими."""
    return config.load()


def _test_settings(tmp_path, monkeypatch, base):
    def path(key, name):
        value = tmp_path / name
        monkeypatch.setenv(key, str(value))  # CLI и дочерние процессы должны видеть те же пути
        return value

    return replace(
        base,
        db_path=path("BRANDS_DB", "db.sqlite"),
        cache_dir=path("BRANDS_CACHE", "cache"),
        export_dir=path("BRANDS_EXPORT", "export"),
        site=replace(base.site, out_dir=path("BRANDS_SITE", "site")),
        reports_dir=path("BRANDS_REPORTS", "reports"),
        declarations_path=path("BRANDS_DECLARATIONS", "declarations.sqlite"),
        owner_pages_path=path("BRANDS_OWNER_PAGES", "owner-pages.toml"),
        # У Settings заморожены поля, но эти словари можно менять. Их значения неизменяемы.
        magnit_categories=base.magnit_categories.copy(), categories=base.categories.copy(),
        retailer_inns=base.retailer_inns.copy(), retailer_names=base.retailer_names.copy(),
        host_intervals=base.host_intervals.copy(),
    )


@pytest.fixture
def settings(tmp_path, monkeypatch, _base_settings):
    return _test_settings(tmp_path, monkeypatch, _base_settings)


@pytest.fixture(scope="session")
def _site_snapshot(tmp_path_factory, _schema_template, _base_settings):
    """Одна выгрузка на сессию. Тесты, меняющие файлы или базу, делают собственную через make_export."""
    from brands import db
    from sitedata import make_export

    temp = tempfile.TemporaryDirectory(prefix="site-snapshot-", dir=tmp_path_factory.getbasetemp())
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(clock, "_override", FIXED_NOW)
            snapshot = _test_settings(Path(temp.name), patch, _base_settings)
            shutil.copyfile(_schema_template, snapshot.db_path)
            with closing(db.connect(snapshot.db_path)) as connection:
                connection.execute("PRAGMA synchronous = OFF")  # только временная база снимка, как в _fast_sqlite
                db.seed(connection, snapshot)
                make_export(connection, snapshot)
        yield snapshot
    finally:
        # На Windows каталог export иногда ещё занят при завершении сессии.
        try:
            temp.cleanup()
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            time.sleep(0.2)
            temp.cleanup()


@pytest.fixture
def d(_site_snapshot):
    """Каждый тест заново читает JSON, чтобы правки вложенных данных и кеши страниц не попадали к соседям."""
    from brands.site.data import Data

    return Data.load(_site_snapshot.export_dir)


@pytest.fixture(scope="session")
def site_out(_site_snapshot):
    """Одна настоящая сборка для проверок, которые только читают готовые страницы."""
    from brands.site import build

    site = replace(_site_snapshot.site, public=False, contact_email="")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(clock, "_override", FIXED_NOW)
        build.build(_site_snapshot.export_dir, site)
    return site.out_dir


@pytest.fixture
def con(settings):
    from brands import db

    connection = db.connect(settings.db_path)
    db.seed(connection, settings)
    yield connection
    connection.close()


@pytest.fixture(scope="session")
def site_out_public(_site_snapshot):
    from brands.site import build

    site = replace(_site_snapshot.site, public=True, contact_email="errors@ktovladeet.ru",
                   out_dir=_site_snapshot.site.out_dir.with_name("public"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(clock, "_override", FIXED_NOW)
        build.build(_site_snapshot.export_dir, site)
    return site.out_dir


def pytest_collection_modifyitems(items):
    for item in items:
        if item.get_closest_marker("live") or item.get_closest_marker("slow"):
            item.add_marker(pytest.mark.integration)
