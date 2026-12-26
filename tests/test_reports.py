"""Шаг reports (спецификация 2б, 7.3–7.4): забор жалоб, очередь перепроверки, сообщение владельцу без записи в базу."""
import dataclasses
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from brands import db, resolve
from brands.persons import find_leaks
from brands.steps import reports
from sitedata import HOLDINGS, MULTON, make_export

KEY = f"{MULTON}|owner|{HOLDINGS}"


def pull(files: dict[str, str]):
    """Подмена rsync: «забирает» файлы в inbox (последний аргумент команды)."""
    def runner(cmd, check, timeout):
        runner.cmd = cmd
        for name, body in files.items():
            (Path(cmd[-1]) / name).write_text(body, encoding="utf-8")
    return runner


def report(edge, what="share", note=""):
    return json.dumps({"edge": edge, "what": what, "note": note, "received_at": "2026-10-08T11:00:00Z"},
                      ensure_ascii=False)


@pytest.fixture
def live(settings, monkeypatch):
    monkeypatch.setenv("REPORTS_SSH_KEY", "/home/deploy/.ssh/ktovladeet_reports")
    return dataclasses.replace(settings, site=dataclasses.replace(settings.site, reports_source="deploy@example.invalid:new/"))


def test_pull_command(live):
    cmd = reports.pull_command(live.site, "/k", Path("/x/inbox"))
    assert reports.pull_command(dataclasses.replace(live.site, reports_source="host:new"), "/k", Path("/in"))[-2] == "host:new/"
    assert "StrictHostKeyChecking=yes" in cmd[5] and "UserKnownHostsFile=" in cmd[5] and cmd[6] == "--"
    assert cmd[:4] == ["rsync", "-rt", "--remove-source-files", "--exclude=.*"]
    assert cmd[-2:] == ["deploy@example.invalid:new/", "/x/inbox/"]
    assert "-i /k -p 22" in cmd[5] and "IdentitiesOnly=yes" in cmd[5]
    # rsync сам делит строку -e по пробелам с учётом кавычек: путь с пробелом — в кавычках
    assert "-i '/home/u c/key' -p" in reports.pull_command(live.site, "/home/u c/key", Path("/x/inbox"))[5]


@pytest.mark.parametrize("source", ["-e:public/", "host:/var", "host:new/..", "deploy@example.invalid:", "deploy@example.invalid:./", "deploy@example.invalid:~/"])
def test_source_must_be_a_subdirectory(con, live, source):
    # ключ без rrsync и --remove-source-files из корня забрали бы и удалили домашний каталог на сервере сайта
    def boom(*args, **kwargs):
        raise AssertionError("rsync не должен вызываться")
    root = dataclasses.replace(live, site=dataclasses.replace(live.site, reports_source=source))
    assert reports.run(con, root, runner=boom)["errors"] == 1


def test_reports_are_queued_and_note_goes_only_to_the_owner(con, live):
    make_export(con, live)
    sent = []
    runner = pull({"20261008T110000-aa.json": report(resolve.edge_id(KEY), note="Иванов Иван продал долю в 2025"),
                   "20261008T110001-bb.json": report("ffffffffffffffff", what="other"),
                   "20261008T110002-cc.json": "{испорчено"})
    assert reports.run(con, live, runner=runner, send=lambda text: sent.append(text) or True) == \
        {"reports": 1, "stale": 1, "errors": 1, "unsent": 0}
    rows = [tuple(r) for r in con.execute("SELECT edge_key, what, status FROM report ORDER BY id")]
    assert rows == [(KEY, "share", "queued"), (None, "other", "stale")]
    assert [tuple(r) for r in con.execute("SELECT edge_key, done_at FROM recheck")] == [(KEY, None)]
    assert find_leaks(db.dump_text(con), ["Иванов Иван"]) == []  # пояснение в базу не попало
    (message,) = sent
    assert "ООО «Мултон Партнерс»: владелец — Coca-Cola HBC Holdings B.V. — неверная доля: Иванов Иван" in message
    assert "в выкладке его уже нет" in message
    assert list((live.reports_dir / "inbox").iterdir()) == []
    assert list((live.reports_dir / "outbox").iterdir()) == []
    assert (live.reports_dir / "bad" / "20261008T110002-cc.json").is_file()


def test_unsent_note_waits_on_disk_and_is_not_queued_twice(con, live):
    make_export(con, live)
    outbox = live.reports_dir / "outbox"
    outbox.mkdir(parents=True)  # прежняя очередь с обычными правами
    runner = pull({"a.json": report(resolve.edge_id(KEY), note="продано в 2025")})
    assert reports.run(con, live, runner=runner, send=lambda text: False)["unsent"] == 1  # Telegram недоступен
    if os.name == "posix":
        assert stat.S_IMODE(outbox.stat().st_mode) == 0o700
        assert stat.S_IMODE((outbox / "a.txt").stat().st_mode) == 0o600
    sent = []
    assert reports.run(con, live, runner=pull({}), send=lambda text: sent.append(text) or True)["unsent"] == 0
    (message,) = sent
    assert "продано в 2025" in message
    assert con.execute("SELECT count(*) FROM report").fetchone()[0] == 1
    assert find_leaks(db.dump_text(con), ["продано в 2025"]) == []
    assert list((live.reports_dir / "outbox").iterdir()) == []


def test_report_from_published_build_survives_an_unpublished_replacement(con, live):
    make_export(con, live)
    shown = resolve.latest_ok_build(con)
    con.execute("INSERT INTO build(created_at, status, stats) VALUES ('2026-10-09', 'ok', '{}')")
    assert not reports.edge_keys(con)
    item = json.loads(report(resolve.edge_id(KEY)))
    item["build"] = shown
    counts = reports.run(con, live, runner=pull({"previous.json": json.dumps(item)}), send=lambda _: True)
    assert counts["reports"] == 1
    assert con.execute("SELECT edge_key FROM recheck").fetchone()[0] == KEY


def test_committed_report_is_not_queued_again_after_failed_inbox_removal(con, live, monkeypatch):
    make_export(con, live)
    runner = pull({"a.json": report(resolve.edge_id(KEY), note="пояснение")})
    unlink = Path.unlink

    def interrupted(path, *args, **kwargs):
        if path == live.reports_dir / "inbox" / "a.json":
            raise OSError("interrupted after commit")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupted)
        with pytest.raises(OSError, match="after commit"):
            reports.run(con, live, runner=runner, send=lambda text: True)
    sent = []
    counts = reports.run(con, live, runner=pull({}), send=lambda text: sent.append(text) or True)
    assert counts == {"reports": 0, "stale": 0, "errors": 0, "unsent": 0}
    assert con.execute("SELECT count(*) FROM report").fetchone()[0] == 1
    assert len(sent) == 1 and sent[0].count("пояснение") == 1
    assert list((live.reports_dir / "inbox").iterdir()) == []


def test_bad_report_name_collision_preserves_both_files(con, live):
    bad = live.reports_dir / "bad"
    bad.mkdir(parents=True)
    (bad / "a.json").write_text("old malformed report", encoding="utf-8")
    counts = reports.run(con, live, runner=pull({"a.json": "new malformed report"}), send=lambda text: True)
    assert counts["errors"] == 1
    assert sorted(p.read_text(encoding="utf-8") for p in bad.iterdir()) == [
        "new malformed report", "old malformed report"]


def test_failed_outbox_write_rolls_back_receipt_and_report(con, live, monkeypatch):
    make_export(con, live)
    replace = Path.replace

    def interrupted(path, target):
        if path.parent == live.reports_dir / "outbox":
            raise OSError("outbox unavailable")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupted)
        with pytest.raises(OSError, match="outbox unavailable"):
            reports.run(con, live, runner=pull({"a.json": report(resolve.edge_id(KEY))}), send=lambda text: True)
    assert con.execute("SELECT count(*) FROM report").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM report_file").fetchone()[0] == 0
    assert not list((live.reports_dir / "outbox").iterdir())
    assert reports.run(con, live, runner=pull({}), send=lambda text: True)["reports"] == 1


def test_failed_pull_still_sends_the_waiting_notes(con, live, capsys):
    # сервер сайта недоступен: строки, ждущие в outbox, всё равно уходят владельцу; сбой rsync — в errors и в журнал
    make_export(con, live)
    runner = pull({"a.json": report(resolve.edge_id(KEY), note="продано в 2025")})
    reports.run(con, live, runner=runner, send=lambda text: False)

    def down(cmd, check, timeout):
        raise subprocess.CalledProcessError(255, cmd[0])

    sent = []
    counts = reports.run(con, live, runner=down, send=lambda text: sent.append(text) or True)
    assert counts["errors"] == 1 and counts["unsent"] == 0 and "продано в 2025" in sent[0]
    assert "rsync" in capsys.readouterr().err


def test_partly_sent_list_resends_only_the_rest(con, live):
    make_export(con, live)
    edge = resolve.edge_id(KEY)
    runner = pull({f"{i}.json": report(edge, note=f"пояснение {i} " + "x" * 2000) for i in range(3)})
    answers = iter([True, False])
    assert reports.run(con, live, runner=runner, send=lambda text: next(answers))["unsent"] == 2
    sent = []
    reports.run(con, live, runner=pull({}), send=lambda text: sent.append(text) or True)
    assert "пояснение 0" not in "".join(sent) and "пояснение 1" in sent[0] and "пояснение 2" in sent[1]
    assert con.execute("SELECT count(*) FROM report").fetchone()[0] == 3


@pytest.mark.parametrize("body", [
    report("zzzz"),                                                                  # не id звена
    json.dumps({"edge": resolve.edge_id(KEY), "what": "owner", "received_at": "вчера"}),  # не ISO-время
    json.dumps({"edge": resolve.edge_id(KEY), "what": ["owner"], "received_at": "2026-10-08T11:00:00Z"}),
    json.dumps([1, 2]),
])
def test_malformed_report_goes_to_bad(con, live, body):
    make_export(con, live)
    assert reports.run(con, live, runner=pull({"a.json": body}), send=lambda text: True)["errors"] == 1
    assert (live.reports_dir / "bad" / "a.json").is_file()
    assert con.execute("SELECT count(*) FROM report").fetchone()[0] == 0


def test_new_report_requeues_a_checked_edge(con, live):
    make_export(con, live)
    con.execute("INSERT INTO recheck(edge_key, requested_at, done_at, result) VALUES (?, 'x', 'y', 'confirmed')",
                (KEY,))
    reports.run(con, live, runner=pull({"a.json": report(resolve.edge_id(KEY))}), send=lambda text: True)
    assert tuple(con.execute("SELECT done_at, result FROM recheck").fetchone()) == (None, None)


def test_new_report_keeps_place_of_an_unchecked_edge(con, live):
    make_export(con, live)
    con.execute("INSERT INTO recheck(edge_key, requested_at) VALUES (?, '2026-10-01T00:00:00+00:00')", (KEY,))
    reports.run(con, live, runner=pull({"a.json": report(resolve.edge_id(KEY))}), send=lambda text: True)
    assert con.execute("SELECT requested_at FROM recheck").fetchone()[0] == "2026-10-01T00:00:00+00:00"


def test_empty_source_skips_without_rsync(con, settings, capsys):
    def boom(*args, **kwargs):
        raise AssertionError("rsync не должен вызываться")
    empty = dataclasses.replace(settings, site=dataclasses.replace(settings.site, reports_source=""))
    assert reports.run(con, empty, runner=boom) == {"reports": 0, "stale": 0, "errors": 0, "unsent": 0}
    assert "пропущен" in capsys.readouterr().err


def test_missing_key_keeps_processing_the_local_outbox(con, live, monkeypatch):
    monkeypatch.delenv("REPORTS_SSH_KEY")
    outbox = live.reports_dir / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "a.txt").write_text("Проверка очереди", encoding="utf-8")
    sent = []
    counts = reports.run(con, live, runner=pull({}), send=lambda text: sent.append(text) or True)
    assert counts["errors"] == 1 and counts["unsent"] == 0
    assert len(sent) == 1 and "Проверка очереди" in sent[0]


@pytest.mark.parametrize("batch", [False, True])
def test_unreadable_report_cannot_block_delivery_of_the_next(con, live, monkeypatch, capsys, batch):
    from brands import notify

    monkeypatch.setattr(notify, "matrix_enabled", lambda: False)
    sent = []
    monkeypatch.setattr(notify, "send_telegram", lambda text, echo: sent.append(text) or True)
    outbox = live.reports_dir / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "a.txt").write_bytes(b"private\xff")
    (outbox / "b.txt").write_text("Сообщение", encoding="utf-8")
    send = (lambda text: sent.append(text) or True) if batch else None
    assert reports.run(con, live, runner=pull({}), send=send)["unsent"] == 1
    assert sorted(p.name for p in outbox.glob("*.txt")) == ["a.txt"]
    assert len(sent) == 1 and sent[0].endswith("\nСообщение")
    if batch:
        assert sent[0].splitlines()[0].endswith(" — 1")
    error = capsys.readouterr().err
    assert "a.txt" in error and "UnicodeDecodeError" in error and "private" not in error


@pytest.mark.parametrize("length", [1000, reports.CHUNK * 2])
def test_long_list_is_split_into_messages(length):
    parts = reports.messages("заголовок", ["x" * length] * 10)
    assert len(parts) > 1 and all(len(text) <= reports.CHUNK for text, _ in parts)
    assert parts[1][0].startswith("заголовок (продолжение)")
    assert sum(n for _, n in parts) == 10  # сколько строк ушло в каждую часть — чтобы удалить их после отправки


def test_merged_report_reaches_original_claim_even_if_collected_late(con, live, monkeypatch):
    from brands.steps import recheck
    from test_resolve import shelf_label

    old = shelf_label(con, "1", "Сады", "3400000011", "Bonaaqua")
    new = old.replace("bonaaqua", "bonaqua")
    build = resolve.run(con, dataclasses.replace(live, brand_variants={})).build_id
    body = json.dumps({**json.loads(report(resolve.edge_id(old))), "build": build})
    reports.run(con, live, runner=pull({"first.json": body}), send=lambda text: True)
    con.execute("INSERT INTO recheck(edge_key, requested_at) VALUES (?, '2026-10-09')", (new,))
    resolve.run(con, live)
    assert [tuple(r) for r in con.execute("SELECT edge_key, requested_at FROM recheck")] == [
        (new, con.execute("SELECT pulled_at FROM report").fetchone()[0])]
    monkeypatch.setattr(recheck, "check_claim", lambda *args: ("unavailable", ""))
    assert recheck.check_edge(con, new, None) == "unavailable"
    reports.run(con, live, runner=pull({"late.json": body}), send=lambda text: True)
    assert [r[0] for r in con.execute("SELECT edge_key FROM report")] == [old, old]
    assert [r[0] for r in con.execute("SELECT edge_key FROM recheck WHERE done_at IS NULL")] == [new]
    monkeypatch.setattr(recheck, "check_claim", lambda *args: ("confirmed", ""))
    assert recheck.check_edge(con, new, None) == "confirmed"
    status = reports.status(con, live.reports_dir)
    assert (status["attempts_last_7_days"], status["verified_last_7_days"], status["unavailable_last_7_days"]) == (2, 1, 1)
    assert con.execute("SELECT count(*) FROM claim_check").fetchone()[0] == 2


def test_delivery_alarm_uses_only_remaining_outbox(con, live):
    from brands import clock, problems

    folder = live.reports_dir / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "old.txt"
    file.write_text("test", encoding="utf-8")
    then = clock.now().timestamp() - 23 * 3600
    os.utime(file, (then, then))
    reports.run(con, live, runner=pull({}), send=lambda text: False)
    assert "reports:delivery" in problems.load(live)
    reports.run(con, live, runner=pull({}), send=lambda text: True)
    assert "reports:delivery" not in problems.load(live)
