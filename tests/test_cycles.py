import http.client
import json
import sqlite3
import urllib.error
from importlib import resources

import pytest

from brands import cli, db, notify, problems, resolve


@pytest.fixture
def sent(monkeypatch):
    """Проблемы конвейера в Telegram не уходят (решение владельца 2026-10-15) — тесты проверяют, что список пуст."""
    messages: list[str] = []
    monkeypatch.setattr(notify, "send", lambda text, echo=True: messages.append(text) or True)
    return messages


@pytest.fixture
def shared_con(settings, monkeypatch):
    """Одна база в памяти на все вызовы cli.main в тесте: время уходило на схему в файле, сброс WAL при закрытии
    и fsync каждого COMMIT в step_run (на нагруженной машине — больше секунды). Логика циклов от этого не меняется."""
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(resources.files("brands").joinpath("schema.sql").read_text(encoding="utf-8"))
    db.seed(connection, settings)
    monkeypatch.setattr(cli.Ctx, "con", property(lambda self: connection))
    yield connection
    connection.close()


def test_cycle_runs_all_steps_and_reports_failures(shared_con, settings, monkeypatch, sent):
    calls = []

    def ok(name):
        return lambda ctx: calls.append(name) or {"n": 1}

    for name in cli.CYCLES["nightly"]:
        monkeypatch.setitem(cli.STEPS, name, ok(name))
    monkeypatch.setitem(cli.STEPS, "owners", lambda ctx: 1 / 0)
    assert cli.main(["nightly"]) == 1
    assert calls == ["reports", "recheck", "manufacturers", "foreign", "resolve", "export", "site", "publish"]
    assert "owners" in problems.load(settings)["failed:nightly"]["what"] and not sent
    monkeypatch.setitem(cli.STEPS, "owners", ok("owners"))
    assert cli.main(["nightly"]) == 0
    assert "failed:nightly" not in problems.load(settings)


def stub_nightly(monkeypatch, failing: str | None = None) -> list[str]:
    calls: list[str] = []
    for name in cli.CYCLES["nightly"]:
        monkeypatch.setitem(cli.STEPS, name, lambda ctx, name=name: calls.append(name) or {"n": 1})
    if failing:
        monkeypatch.setitem(cli.STEPS, failing, lambda ctx: calls.append(failing) or 1 / 0)
    return calls


@pytest.mark.parametrize("failing, skipped", [
    ("site", ["publish"]),
    ("export", ["site", "publish"]),
    ("resolve", ["export", "site", "publish"]),
])
def test_failed_step_skips_its_dependants(shared_con, settings, monkeypatch, capsys, sent, failing, skipped):
    # упавшая сборка не выкладывается: зависимые шаги не запускаются и в step_run не пишутся
    calls = stub_nightly(monkeypatch, failing)
    assert cli.main(["nightly"]) == 1
    assert calls == [s for s in cli.CYCLES["nightly"] if s not in skipped]
    logged = {r[0] for r in shared_con.execute("SELECT step FROM step_run")}
    assert not logged & set(skipped)
    out = capsys.readouterr().out
    assert all(f"{s}: пропущен — не прошёл" in out for s in skipped)
    what = problems.load(settings)["failed:nightly"]["what"]
    assert f"упали шаги {failing}; пропущены {', '.join(skipped)}" in what and not sent


def test_broken_export_stops_site_and_publish(con, shared_con, settings, monkeypatch, sent):
    """Выгрузка с битой ссылкой: проверка в шаге site падает, и publish в ночном цикле не запускается."""
    import json

    from sitedata import make_export

    path = make_export(con, settings) / "edges.json"
    edges = json.loads(path.read_text(encoding="utf-8"))
    edges[0]["sources"] = [9999]
    path.write_text(json.dumps(edges), encoding="utf-8")
    calls = stub_nightly(monkeypatch)
    monkeypatch.setitem(cli.STEPS, "site", cli.step_site)
    assert cli.main(["nightly"]) == 1
    assert "publish" not in calls
    assert "упали шаги site; пропущены publish" in problems.load(settings)["failed:nightly"]["what"]


def test_llm_error_text_stays_out_of_the_journal(shared_con, settings, monkeypatch, capsys, sent):
    # в тексте ошибки шлюза LLM бывает ответ модели, а в нём — имена людей со страницы
    from brands.llm import LlmBadOutput

    def failing(ctx):
        raise LlmBadOutput("в ответе нет JSON-объекта: 'Акционер — Иванов Иван Иванович'")

    stub_nightly(monkeypatch)
    monkeypatch.setitem(cli.STEPS, "manufacturers", failing)
    assert cli.main(["nightly"]) == 1
    journal = [r[0] for r in shared_con.execute("SELECT message FROM step_run WHERE step = 'manufacturers'")]
    assert journal == ["LlmBadOutput"]
    assert "Иванов" not in capsys.readouterr().err


def test_held_build_is_still_exported_and_published(shared_con, settings, monkeypatch, sent):
    # held — штатный исход resolve: выгрузка, сайт и выкладка идут с последней принятой сборкой
    calls = stub_nightly(monkeypatch)
    monkeypatch.setitem(cli.STEPS, "resolve", cli.step_resolve)
    monkeypatch.setattr(resolve, "run", lambda con, s, accept_held=False: resolve.BuildResult(
        7, "held", {"ratio_top": 0.5, "ratio_removed": 0.0}, []))
    assert cli.main(["nightly"]) == 0
    assert calls[-3:] == ["export", "site", "publish"] and "held" in problems.load(settings)


def test_held_build_becomes_problem_until_accepted(settings, monkeypatch, sent):
    held = resolve.BuildResult(7, "held", {"ratio_top": 0.08, "ratio_removed": 0.0},
                               [{"change": "added", "entity": "edge:brand:b0|manufacturer|org:ru:1",
                                 "before": None, "after": "registry"},
                                {"change": "changed", "entity": "top:brand:b0",
                                 "before": '["org:ru:1"]', "after": '["org:xx:US:2"]'}])
    monkeypatch.setattr(resolve, "run", lambda con, s, accept_held=False: held)
    assert cli.main(["resolve"]) == 0
    what, proposal = problems.load(settings)["held"]["what"], problems.load(settings)["held"]["proposal"]
    assert "b0: org:ru:1 → org:xx:US:2" in what and "edge:" not in what and "accept-held" in proposal
    assert not sent
    accepted = resolve.BuildResult(8, "ok", {"ratio_top": 0.08, "ratio_removed": 0.0}, [])
    monkeypatch.setattr(resolve, "run", lambda con, s, reviewed_build: accepted if reviewed_build == 7 else held)
    assert cli.main(["accept-held", "7"]) == 0
    assert "held" not in problems.load(settings)


def test_problem_keeps_its_first_date(settings):
    import datetime as dt

    from brands import clock

    problems.report(settings, "k", "заголовок", "было", "сделать")
    first = problems.load(settings)["k"]["since"]
    clock.set_now(clock.now() + dt.timedelta(days=3))
    problems.report(settings, "k", "заголовок", "стало", "сделать")
    assert problems.load(settings)["k"] == {"title": "заголовок", "what": "стало", "proposal": "сделать",
                                            "priority": "P2", "since": first}


def test_notify_without_token_goes_to_stderr(monkeypatch, capsys):
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    assert notify.send("проверка") is False
    assert "проверка" in capsys.readouterr().err


def test_private_notify_keeps_text_out_of_the_log(monkeypatch, capsys):
    # пояснения жалоб — слова посетителей: при сбое отправки в журнал (stderr → journald) идёт только длина
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    assert notify.send("Иванов Иван пишет: владелец другой", echo=False) is False
    err = capsys.readouterr().err
    assert "Иванов" not in err and "не отправлено" in err


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("https://api.telegram.org/bot123:abc/sendMessage", 401, "Unauthorized", {}, None),
    http.client.InvalidURL("URL can't contain control characters. '/bot123:abc /sendMessage' (found at least ' ')"),
])
def test_notify_failure_keeps_the_token_out_of_the_log(monkeypatch, capsys, error):
    # токен бота — в адресе запроса; InvalidURL (не OSError) с ним в тексте уходил трейсбеком в journald
    def fail(request, timeout):
        raise error

    monkeypatch.setenv("TG_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TG_CHAT_ID", "42")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fail)
    assert notify.send("сообщение") is False
    err = capsys.readouterr().err
    assert "123:abc" not in err and type(error).__name__ in err


def test_reports_step_sends_privately_and_retries_only_the_failed_channel(monkeypatch, tmp_path):
    from brands.steps import reports

    sent_to_matrix, seen = [], []
    (tmp_path / "a.txt").write_text("текст", encoding="utf-8")
    monkeypatch.setenv("TG_BOT_TOKEN", "stub")
    monkeypatch.setenv("TG_CHAT_ID", "42")
    monkeypatch.setattr(notify, "matrix_enabled", lambda: True)
    monkeypatch.setattr(notify, "send_matrix", lambda text, delivery_id: sent_to_matrix.append(delivery_id) or True)
    monkeypatch.setattr(notify, "send_telegram", lambda text, echo=True: seen.append(echo) or len(seen) == 2)
    assert reports._deliver_private(tmp_path) == 1
    assert reports._deliver_private(tmp_path) == 0
    assert seen == [False, False] and sent_to_matrix == ["report-a"]


def test_matrix_only_confirms_messages_reports_and_rechecks(con, settings, monkeypatch):
    from brands.steps import recheck, reports

    delivered = []
    monkeypatch.setenv("MATRIX_ACCESS_TOKEN", "stub")
    monkeypatch.setenv("MATRIX_ROOM_ID", "!room:matrix.example.invalid")
    monkeypatch.setattr(notify, "send_matrix", lambda text, delivery_id=None: delivered.append(delivery_id) or True)
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **kw: pytest.fail("нет настроек Telegram"))
    assert notify.send("проверка")
    outbox = settings.reports_dir / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "a.txt").write_text("текст", encoding="utf-8")
    status = reports.status(con, settings.reports_dir)
    assert status["telegram_pending"] == 0 and status["matrix_pending"] == 1
    assert reports._deliver_private(outbox) == 0
    con.execute("INSERT INTO recheck_notice(edge_key, corrected) VALUES ('org:a|owner|org:b', 0)")
    recheck._send_notices(con)
    assert con.execute("SELECT COUNT(*) FROM recheck_notice").fetchone()[0] == 0
    assert delivered == [None, "report-a", "recheck-1"]


def test_notify_posts_to_telegram(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout):
        seen["url"], seen["body"] = request.full_url, request.data
        return Response()

    monkeypatch.setenv("TG_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TG_CHAT_ID", "42")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    assert notify.send("сообщение") is True
    assert seen["url"] == "https://api.telegram.org/bot123:abc/sendMessage" and b'"chat_id": "42"' in seen["body"]


def test_sigterm_unwinds_the_command(settings):
    # systemctl stop и таймаут юнита шлют SIGTERM: без обработчика процесс умирает, не выйдя из with и finally, —
    # временный каталог с PDF пояснений ГИР БО остался бы на диске
    import signal

    previous = signal.getsignal(signal.SIGTERM)
    try:
        for argv in (["notify-failure", "brands-weekly.service"], ["restore-check", "absent"], ["init"]):
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            try:
                cli.main(argv)
            except FileNotFoundError:
                assert argv[0] == "restore-check"
            with pytest.raises(SystemExit) as stopped:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            assert stopped.value.code == 128 + signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.mark.parametrize("relative", [None, "other/db.sqlite"])
def test_failure_without_config_uses_project_root(tmp_path, monkeypatch, relative):
    from brands import config

    root = tmp_path / "project"
    monkeypatch.setattr(config, "ROOT", root)
    monkeypatch.chdir(tmp_path)
    if relative is None:
        monkeypatch.delenv("BRANDS_DB", raising=False)
    else:
        monkeypatch.setenv("BRANDS_DB", relative)
    assert cli.main(["notify-failure", "brands-weekly.service"]) == 0
    assert (root / (relative or "data/brands.sqlite")).with_name("problems.json").is_file()


def test_schedule_change_keeps_previous_completions_and_checks_new_windows(con, settings):
    import datetime as dt

    from brands import clock, store

    def overdue(now):
        clock.set_now(dt.datetime.fromisoformat(now + "+03:00"))
        assert cli.main(["check-schedule"]) == 0
        return problems.load(settings).keys() & {"schedule:monthly", "schedule:weekly", "schedule:backup"}

    store.meta_set(con, "cycle_completed:monthly", "2026-12-03T01:33:35+00:00")
    store.meta_set(con, "cycle_completed:weekly", "2026-12-20T02:16:02+00:00")
    assert overdue("2026-12-26T19:00") == {"schedule:backup"}
    store.meta_set(con, "backup_verified_at", "2026-12-27T00:55:00+03:00")
    store.meta_set(con, "cycle_completed:weekly", "2026-12-27T02:18:06+00:00")
    assert overdue("2026-12-27T19:00") == set()
    assert overdue("2026-12-28T03:04") == set()
    assert overdue("2026-12-28T03:05") == {"schedule:backup"}

    store.meta_set(con, "backup_verified_at", "2027-01-03T00:55:00+03:00")
    assert overdue("2027-01-03T12:19") == set()
    store.meta_set(con, "cycle_completed:weekly", "2027-01-03T05:16:00+03:00")
    assert overdue("2027-01-03T12:20") == {"schedule:weekly"}
    store.meta_set(con, "cycle_completed:weekly", "2027-01-03T08:16:00+03:00")
    assert overdue("2027-01-03T19:00") == set()


def test_monthly_completion_expires_when_the_next_window_closes(con, settings):
    import datetime as dt

    from brands import clock, store

    store.meta_set(con, "cycle_completed:monthly", "2026-12-03T01:33:35+00:00")
    for now, overdue in [("2027-01-02T19:00", False), ("2027-01-04T00:39", False),
                         ("2027-01-04T00:40", True), ("2027-01-04T19:00", True)]:
        clock.set_now(dt.datetime.fromisoformat(now + "+03:00"))
        assert cli.main(["check-schedule"]) == 0
        assert ("schedule:monthly" in problems.load(settings)) is overdue
    store.meta_set(con, "cycle_completed:monthly", "2027-01-04T15:00:00+00:00")
    assert cli.main(["check-schedule"]) == 0
    assert "schedule:monthly" not in problems.load(settings)


def test_failed_unit_is_a_problem_until_its_cycle_passes(shared_con, settings, monkeypatch, sent):
    assert cli.main(["notify-failure", "brands-weekly.service"]) == 0
    assert "brands-weekly.service" in problems.load(settings)["unit:brands-weekly.service"]["title"] and not sent
    for name in cli.CYCLES["weekly"]:
        monkeypatch.setitem(cli.STEPS, name, lambda ctx: {"n": 1})
    assert cli.main(["weekly"]) == 0
    assert problems.load(settings) == {}


def test_weekly_step_failing_two_runs_a_week_apart_alerts(shared_con, settings, monkeypatch, sent):
    import datetime as dt

    from brands import clock

    for name in cli.CYCLES["weekly"]:
        monkeypatch.setitem(cli.STEPS, name, lambda ctx: {"errors": 1})
    assert cli.main(["weekly"]) == 0
    assert "noisy:weekly" not in problems.load(settings)  # один прогон — ещё не «неделя»
    clock.set_now(clock.now() + dt.timedelta(days=7))
    assert cli.main(["weekly"]) == 0
    assert "linkcheck" in problems.load(settings)["noisy:weekly"]["what"] and not sent


def test_week_of_source_errors_raises_alert(shared_con, settings, monkeypatch, sent):
    import datetime as dt

    from brands import clock

    for name in cli.CYCLES["weekly"]:
        monkeypatch.setitem(cli.STEPS, name, lambda ctx: {"errors": 2})
    for _ in range(6):  # шесть суток подряд с ошибками — ещё не неделя
        assert cli.main(["weekly"]) == 0
        clock.set_now(clock.now() + dt.timedelta(days=1))
    assert "noisy:weekly" not in problems.load(settings)
    assert cli.main(["weekly"]) == 0  # седьмой прогон за 7 суток
    assert "gaps" in problems.load(settings)["noisy:weekly"]["what"] and not sent
    monkeypatch.setitem(cli.STEPS, "gaps", lambda ctx: {"n": 1})
    monkeypatch.setitem(cli.STEPS, "girbo", lambda ctx: {"n": 1})
    monkeypatch.setitem(cli.STEPS, "linkcheck", lambda ctx: {"n": 1})
    assert cli.main(["weekly"]) == 0
    assert "noisy:weekly" not in problems.load(settings)


def test_monthly_cycle_checks_declarations_after_the_shelf():
    assert cli.CYCLES["monthly"] == ("rospatent", "shelf", "declarations", "cache-maintenance")


def test_egrul_problem_clears_only_after_a_completed_check(shared_con, settings, monkeypatch, sent):
    import httpx

    from brands.http import Http
    from brands.sources.egrul import EgrulError, EgrulLimit

    mode = {"value": "down"}

    def handler(request):
        if request.method == "POST":
            if mode["value"] == "down":
                return httpx.Response(500)
            if mode["value"] == "captcha":
                return httpx.Response(200, json={"captchaRequired": True})
            return httpx.Response(200, json={"t": "synthetic-token"})
        if request.url.path == "/index.html":
            return httpx.Response(200, text="<html></html>")
        return httpx.Response(200, json={"rows": []}) if "/search-result/" in request.url.path else httpx.Response(404)

    def probe(ctx):
        client = ctx.egrul
        counts = {"errors": 0, "stopped": 0}
        if mode["value"] == "unused":
            return counts
        if mode["value"] == "quota":
            client.limit = 0
        for _ in range(3):
            try:
                client.search("синтетическая проверка")
                break
            except EgrulLimit:
                counts["stopped"] = 1
                break
            except EgrulError:
                counts["errors"] += 1
        return counts

    stub_nightly(monkeypatch)
    monkeypatch.setitem(cli.STEPS, "manufacturers", probe)
    for value in ("down", "unused", "captcha", "quota", "ok"):
        mode["value"] = value
        ctx = cli.Ctx(settings)
        ctx.get("http", lambda: Http(settings.cache_dir, {"default": 0.0},
                                   transport=httpx.MockTransport(handler), sleep=lambda s: None))
        try:
            assert cli.run_cycle(ctx, "nightly") == 0
        finally:
            ctx.close()
        assert ("source:egrul" in problems.load(settings)) == (value != "ok")
    assert not sent


@pytest.mark.parametrize("mode", ["offline", "captcha", "available"])
def test_idle_nightly_rechecks_an_existing_egrul_problem(shared_con, settings, monkeypatch, sent, mode):
    import httpx

    from brands import store
    from brands.http import Http
    from brands.sources.egrul import Egrul
    from samples import EGRUL_SEARCH_MULTON, egrul_fixture

    store.upsert_org(shared_con, store.Org(id="ru:7701215046", name="ООО «Проверка»", kind="ru", inn="7701215046"))
    available = mode == "available"
    problems.report(settings, "source:egrul", "ЕГРЮЛ", "Сервис недоступен", "Повторить проверку")
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            if mode == "captcha":
                return httpx.Response(200, json={"captchaRequired": True})
            return httpx.Response(200, json={"t": "S1"}) if available else httpx.Response(500)
        if "/search-result/" in request.url.path:
            return httpx.Response(200, json={"rows": EGRUL_SEARCH_MULTON})
        if "/vyp-status/" in request.url.path:
            return httpx.Response(200, json={"status": "ready"})
        if "/vyp-download/" in request.url.path:
            return httpx.Response(200, content=b"%PDF-synthetic")
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(200, json={})

    stub_nightly(monkeypatch)
    ctx = cli.Ctx(settings)
    http = Http(settings.cache_dir, {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    ctx.get("http", lambda: http)
    ctx.get("egrul", lambda: Egrul(http, pdf_to_text=lambda content: egrul_fixture("multon-partners")))
    try:
        assert cli.run_cycle(ctx, "nightly") == 0
        assert ctx.egrul.used == 1
    finally:
        ctx.close()
    assert ("source:egrul" in problems.load(settings)) == (not available)
    assert shared_con.execute("SELECT owners_checked_at FROM org").fetchone()[0] is None
    assert shared_con.execute("SELECT COUNT(*) FROM source").fetchone()[0] == 0
    assert shared_con.execute("SELECT COUNT(*) FROM claim").fetchone()[0] == 0
    status, message = shared_con.execute("SELECT status, message FROM step_run WHERE step = 'egrul-health'").fetchone()
    assert status == ("ok" if available else "partial")
    assert json.loads(message).get("errors", 0) == int(mode == "offline")
    assert not sent


def test_notify_duplicates_to_matrix_without_leaking_text(monkeypatch, capsys):
    # При отказе Matrix Telegram всё равно получает сообщение, но общей квитанции нет.
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout):
        seen.append(request)
        if "_matrix" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 502, "Bad Gateway", {}, None)
        return Response()

    monkeypatch.setenv("TG_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TG_CHAT_ID", "42")
    monkeypatch.setenv("MATRIX_ACCESS_TOKEN", "syt_stub")
    monkeypatch.setenv("MATRIX_ROOM_ID", "!room:matrix.example.invalid")
    monkeypatch.setenv("MATRIX_HOMESERVER", "https://matrix.example.invalid")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    assert notify.send("Иванов Иван пишет: владелец другой", echo=False) is False
    assert any(r.host == "api.telegram.org" for r in seen)
    mx = next(r for r in seen if "_matrix" in r.full_url)
    assert mx.get_method() == "PUT" and mx.get_header("Authorization") == "Bearer syt_stub"
    assert mx.full_url.startswith("https://matrix.example.invalid/_matrix/client/v3/rooms/%21room%3Amatrix.example.invalid/send/m.room.message/")
    assert json.loads(mx.data) == {"msgtype": "m.text", "body": "Иванов Иван пишет: владелец другой"}
    err = capsys.readouterr().err
    assert "Иванов" not in err and "Matrix" in err


def test_read_only_health_and_closing_stale_runs(con, settings, capsys):
    from brands import clock, health, store

    old = store.start_step(con, "shelf")
    store.start_step(con, "owners")
    con.execute("UPDATE step_run SET started_at=? WHERE id=?", (clock.days_ago_iso(1), old))
    before = db.dump_text(con)
    assert cli.main(["health"]) == 0
    assert len(json.loads(capsys.readouterr().out)["steps"]) == 2
    assert cli.main(["check-db"]) == 0 and before == db.dump_text(con)
    assert health.close_stale(con) == 1 and health.close_stale(con) == 0
    assert json.loads(con.execute("SELECT message FROM step_run WHERE id=?", (old,)).fetchone()[0]) == {"aborted": True}
    sid = store.add_source(con, url="https://example.com", kind="registry", publisher="test", content=b"x")
    store.add_claim(con, subject="org:missing", relation="owner", obj="org:missing", source_id=sid, method="parser")
    assert cli.main(["check-db"]) == 1
    assert health.check_db(con, settings)["self_owner"] == 1
