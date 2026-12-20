import datetime as dt
import os
import shutil
import tempfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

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


def _test_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("BRANDS_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("BRANDS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("BRANDS_EXPORT", str(tmp_path / "export"))
    monkeypatch.setenv("BRANDS_SITE", str(tmp_path / "site"))
    monkeypatch.setenv("BRANDS_REPORTS", str(tmp_path / "reports"))
    monkeypatch.setenv("BRANDS_DECLARATIONS", str(tmp_path / "declarations.sqlite"))
    # не боевой config/owner-pages.toml: файла нет — страниц нет; тест пишет свои страницы в этот путь
    monkeypatch.setenv("BRANDS_OWNER_PAGES", str(tmp_path / "owner-pages.toml"))
    return config.load()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    return _test_settings(tmp_path, monkeypatch)


@pytest.fixture(scope="session")
def site_out(tmp_path_factory, _schema_template):
    """Одна настоящая сборка для проверок, которые только читают готовые страницы.

    Изменение данных/настроек и замена каталога проверяются на отдельных сборках. Общий снимок не меняется.
    """
    from dataclasses import replace

    from brands import db
    from brands.site import build
    from sitedata import make_export

    with TemporaryDirectory(prefix="site-snapshot-", dir=tmp_path_factory.getbasetemp()) as temp:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(clock, "_override", FIXED_NOW)
            snapshot = _test_settings(Path(temp), patch)
            shutil.copyfile(_schema_template, snapshot.db_path)
            with closing(db.connect(snapshot.db_path)) as connection:
                connection.execute("PRAGMA synchronous = OFF")  # только временная база снимка, как в _fast_sqlite
                db.seed(connection, snapshot)
                site = replace(snapshot.site, public=False, contact_email="")
                build.build(make_export(connection, snapshot), site)
        yield snapshot.site.out_dir


@pytest.fixture
def con(settings):
    from brands import db

    connection = db.connect(settings.db_path)
    db.seed(connection, settings)
    yield connection
    connection.close()
