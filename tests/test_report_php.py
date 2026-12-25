"""report.php (спецификация 2б, 7.2) через php CLI и обвязку tests/php/run_report.php; без PHP — пропуск."""
import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from threading import Timer

import pytest

PHP = shutil.which("php")
RUNNER = Path(__file__).resolve().parent / "php" / "run_report.php"
EDGE = "0123456789abcdef"
NOW = 1791460800  # 2026-10-08T12:00:00Z

pytestmark = pytest.mark.skipif(PHP is None, reason="нет PHP")


@pytest.fixture(scope="module")
def php_worker():
    """Один CLI для последовательных запросов. Каталог жалоб и идентификаторы свои у каждого теста."""
    # Только встроенные функции: php.ini хоста не должен уводить диагностику в чужой файл или грузить расширения.
    with subprocess.Popen([PHP, "-n", RUNNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        yield proc
    assert proc.returncode == 0


@pytest.fixture
def box(tmp_path, php_worker):
    reports = tmp_path / "reports"
    (reports / "new").mkdir(parents=True)  # жалобы — в подкаталоге: шаг reports не забирает из корня rrsync
    ids = tmp_path / "ids.txt"
    ids.write_text(f"build=12\n{EDGE}\nffffffffffffffff\n", encoding="utf-8")

    def payload(post, method, ip, raw, headers=None):
        return json.dumps({"server": {"REQUEST_METHOD": method, "REMOTE_ADDR": ip, **(headers or {})},
                           "post": post, "post_b64": {k: base64.b64encode(v).decode() for k, v in raw.items()},
                           "reports": str(reports), "ids": str(ids), "now": NOW})

    def call(post, *, method="POST", ip="203.0.113.7", raw=None, php_options=None, headers=None):
        data = payload(post, method, ip, raw or {}, headers)
        if php_options is not None:  # для проверки stderr и настроек PHP нужен отдельный процесс
            result = subprocess.run([PHP, "-n", *php_options, RUNNER], input=data, capture_output=True,
                                    text=True, encoding="utf-8", timeout=20)
            call.stderr = result.stderr
            assert result.returncode == 0, result.stderr
            return tuple(json.loads(result.stdout))

        timer = Timer(20, php_worker.kill)
        timer.start()
        try:
            php_worker.stdin.write(data + "\n")
            php_worker.stdin.flush()
            reply = php_worker.stdout.readline()
        finally:
            timer.cancel()
        assert reply, "PHP завершился без ответа или превысил 20 с"
        return tuple(json.loads(reply))

    def parallel(post, ips):
        """Запросы с разных адресов одновременно: процессы стартуют все, потом получают вход разом."""
        procs = [(subprocess.Popen([PHP, "-n", RUNNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8"),
                  payload(post, "POST", ip, {})) for ip in ips]
        for proc, data in procs:
            proc.stdin.write(data)
        for proc, _ in procs:
            proc.stdin.close()
        results = []
        for proc, _ in procs:
            assert proc.wait(timeout=20) == 0, proc.stderr.read()
            out = proc.stdout.read()
            assert out.startswith("["), out  # предупреждение PHP вместо ответа
            results.append(tuple(json.loads(out)))
        return results

    call.reports, call.parallel = reports, parallel
    return call


def files(reports: Path) -> list[Path]:
    return sorted(p for p in reports.iterdir() if p.is_file() and not p.name.startswith("."))


def test_valid_report_is_written_without_ip(box):
    assert box({"e": EDGE, "what": "owner", "note": "Компания продана\r\nв 2025 году", "website": ""}) == \
        (303, "/report/thanks/")
    assert files(box.reports) == []
    (path,) = files(box.reports / "new")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"build": 12, "edge": EDGE, "what": "owner", "note": "Компания продана\nв 2025 году",
                    "received_at": "2026-10-08T12:00:00Z"}
    rate = "".join(p.name + p.read_text(encoding="utf-8") for p in (box.reports / ".rate").iterdir())
    assert "203.0.113.7" not in rate and "203.0.113.7" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("post, code", [
    ({"e": EDGE, "what": "owner", "website": "http://spam"}, 400),      # ловушка заполнена
    ({"e": "aaaaaaaaaaaaaaaa", "what": "owner"}, 400),                   # звена нет в ids.txt
    ({"e": "../../etc/passwd", "what": "owner"}, 400),
    ({"e": EDGE, "what": "drop table"}, 400),
    ({"e": EDGE, "what": "other", "note": "я" * 1001}, 400),
])
def test_rejected_reports(box, post, code):
    assert box(post)[0] == code
    assert files(box.reports) == [] and files(box.reports / "new") == []


def test_only_post_and_note_of_1000_chars_is_fine(box):
    assert box({"e": EDGE, "what": "owner"}, method="GET")[0] == 405
    assert box({"e": EDGE, "what": "other", "note": "я" * 1000})[0] == 303


def test_note_not_in_utf8_is_rejected(box):
    # preg_replace с /u на не-UTF-8 отдаёт null — раньше жалоба сохранялась с пустым пояснением
    code, text = box({"e": EDGE, "what": "other"}, raw={"note": "Компания".encode("cp1251")})
    assert code == 400 and "UTF-8" in text
    assert files(box.reports / "new") == []


def day_total(box, n: int) -> None:
    (box.reports / ".rate").mkdir(exist_ok=True)
    (box.reports / ".rate" / "20261008-all").write_text(str(n), encoding="utf-8")


def test_rate_limit_per_day(box):
    day_total(box, 199)
    assert box({"e": EDGE, "what": "share"})[0] == 303  # двухсотая за сутки
    assert box({"e": EDGE, "what": "share"}, ip="198.51.100.1")[0] == 429  # другой адрес, но общий лимит исчерпан
    assert len(files(box.reports / "new")) == 1


def ip_counter(box) -> Path:
    salt = "5a" * 32
    (box.reports / ".salt").write_text(salt, encoding="utf-8")
    key = hashlib.sha256((salt + "203.0.113.7").encode()).hexdigest()
    return box.reports / ".rate" / f"20261008-{key}"


def test_rate_limit_per_ip(box):
    day_total(box, 4)
    counter = ip_counter(box)
    counter.write_text("4", encoding="utf-8")
    assert box({"e": EDGE, "what": "share"})[0] == 303  # пятая с этого адреса
    assert box({"e": EDGE, "what": "share"})[0] == 429
    assert box({"e": EDGE, "what": "share"}, ip="198.51.100.1")[0] == 303  # другой адрес — свой счётчик
    assert counter.read_text(encoding="utf-8") == "5"
    assert len(files(box.reports / "new")) == 2


def test_unusable_ip_counter_does_not_publish_report(box):
    day_total(box, 4)
    ip_counter(box).mkdir()

    assert box({"e": EDGE, "what": "share"})[0] == 503
    assert list((box.reports / "new").iterdir()) == []
    assert (box.reports / ".rate" / "20261008-all").read_text(encoding="utf-8") == "4"


@pytest.mark.slow  # 12 процессов PHP: под нагрузкой >1 с
def test_parallel_requests_do_not_pass_the_limit(box):
    # проверка и увеличение счётчика — под одной блокировкой: одновременные запросы не проходят сверх лимита
    day_total(box, 199)
    (box.reports / ".salt").write_text("5a" * 32, encoding="utf-8")  # соль уже есть: проверяется только счётчик
    results = box.parallel({"e": EDGE, "what": "share"}, [f"198.51.100.{i}" for i in range(12)])
    assert sorted(code for code, _ in results) == [303] + [429] * 11
    assert len(files(box.reports / "new")) == 1
    assert (box.reports / ".rate" / "20261008-all").read_text(encoding="utf-8") == "200"


@pytest.mark.slow  # 12 процессов PHP: под нагрузкой >1 с
def test_first_parallel_requests_share_one_salt(box):
    # соли ещё нет: одновременные первые запросы с одного адреса создают одну соль и один счётчик — лимит держится
    results = box.parallel({"e": EDGE, "what": "share"}, ["203.0.113.7"] * 12)
    assert sorted(code for code, _ in results) == [303] * 5 + [429] * 7
    assert re.fullmatch(r"[0-9a-f]{64}", (box.reports / ".salt").read_text(encoding="utf-8"))
    assert sorted(p.name for p in box.reports.iterdir() if p.name.startswith(".salt")) == [".salt"]
    assert len(list((box.reports / ".rate").glob("*-*"))) == 2  # суточный и один счётчик адреса


def test_unreadable_salt_is_503(box):
    (box.reports / ".salt").write_text("", encoding="utf-8")  # пустая соль: хеш адреса без соли перебирается
    assert box({"e": EDGE, "what": "owner"})[0] == 503
    assert files(box.reports / "new") == []


@pytest.mark.parametrize("disabled", [False, True])
def test_failed_salt_link_is_diagnosed_without_visitor_data(box, disabled):
    if not disabled:
        (box.reports / ".salt").mkdir()  # link не может занять это имя, готовой соли тоже нет
    options = ("-d", "disable_functions=link") if disabled else ()
    assert box({"e": EDGE, "what": "owner", "note": "Личное пояснение"}, php_options=options)[0] == 503
    assert "[report] salt creation failed" in box.stderr
    assert "203.0.113.7" not in box.stderr and "Личное" not in box.stderr
    assert files(box.reports / "new") == []
    assert list(box.reports.glob(".salt-*")) == []


def test_missing_reports_dir_is_503(box):
    shutil.rmtree(box.reports)
    assert box({"e": EDGE, "what": "owner"})[0] == 503


def test_missing_inbox_subdir_is_503(box):
    (box.reports / "new").rmdir()
    assert box({"e": EDGE, "what": "owner"})[0] == 503


@pytest.mark.parametrize("build,code", [("12", 303), ("9", 303), ("13", 400), ("no", 400)])
def test_report_build(box, build, code):
    assert box({"e": EDGE, "what": "owner", "build": build})[0] == code
    if code == 303:
        assert json.loads(files(box.reports / "new")[0].read_text(encoding="utf-8"))["build"] == int(build)


def test_array_fields_and_cross_site_rejected(box):
    valid = {"e": EDGE, "what": "owner"}
    for key in ["e", "what", "note", "website", "build"]:
        assert box({**valid, key: ["x"]}, php_options=[])[0] == 400
        assert not box.stderr
    assert box(valid, headers={"HTTP_SEC_FETCH_SITE": "cross-site"})[0] == 403
    assert box(valid, headers={"HTTP_ORIGIN": "https://other.invalid", "HTTP_HOST": "site.invalid"})[0] == 403


def test_ipv6_limit_is_shared_by_prefix(box):
    for i in range(6):
        assert box({"e": EDGE, "what": "owner"}, ip=f"2001:db8::{i}")[0] == (303 if i < 5 else 429)
    assert box({"e": EDGE, "what": "owner"}, ip="2001:db8:0:1::1")[0] == 303
