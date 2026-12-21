"""Жалобы с сайта (спецификация 2б, 7.3–7.4): забор файлов с сервера сайта (rsync), строки report, очередь recheck,
сообщение владельцу. Пояснение в базу не пишется — только звено, категория и даты: в нём могут быть личные данные."""
from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Callable
from contextlib import closing, contextmanager
from pathlib import Path

from brands import clock, notify, problems, resolve, store
from brands.config import MissingSecret, SiteSettings, secret
from brands.db import tx
from brands.site.text import END_LABELS

WHAT = {"owner": "владелец указан неверно", "share": "неверная доля", "ended": "связь прекращена",
        "renamed": "компания ликвидирована или переименована", "other": "другое"}
RELATIONS = {"owner": "владелец", "holder": "правообладатель", "manufacturer": "производитель",
             "uses_trademark": "товарный знак", "chain_end": "дальше"}
CHUNK = 3500  # notify.send обрезает на 4000 — длинный список уходит несколькими сообщениями
DELIVERY_SECONDS = 120
EDGE_ID = re.compile(r"[0-9a-f]{16}")


def pull_command(site: SiteSettings, key_path: str, inbox: Path) -> list[str]:
    """--remove-source-files: забранное удаляется на сервере сайта; --exclude='.*' — соль, счётчики и недописанные файлы."""
    ssh = (f"ssh -i {shlex.quote(key_path)} -p {site.publish_port} -o BatchMode=yes -o IdentitiesOnly=yes "
           f"-o ConnectTimeout=30 -o StrictHostKeyChecking=accept-new")
    return ["rsync", "-rt", "--remove-source-files", "--exclude=.*", "-e", ssh, site.reports_source,
            f"{inbox.as_posix()}/"]


def edge_keys(con: sqlite3.Connection, build_id: int | None = None) -> dict[str, str]:
    """id звена → «субъект|отношение|объект» в указанной принятой сборке."""
    if build_id is None:
        build_id = resolve.latest_ok_build(con)
    if build_id is None:
        return {}
    rows = con.execute("SELECT subject, relation, object FROM published_edge JOIN build ON build.id = build_id "
                       "WHERE build_id = ? AND build.status = 'ok'", (build_id,))
    return {resolve.edge_id(f"{s}|{r}|{o}"): f"{s}|{r}|{o}" for s, r, o in rows}


def _name(con: sqlite3.Connection, ref: str) -> str:
    kind, _, rest = ref.partition(":")
    table = {"brand": "brand", "org": "org"}.get(kind)
    if table:
        row = con.execute(f"SELECT name FROM {table} WHERE id = ?", (rest,)).fetchone()
        return (f"«{row[0]}»" if kind == "brand" else row[0]) if row else rest
    if kind == "tm":
        return f"знак № {rest}"
    if kind == "end":
        return END_LABELS.get(rest, rest)
    return ref


def describe(con: sqlite3.Connection, key: str) -> str:
    subject, relation, obj = key.split("|", 2)
    return f"{_name(con, subject)}: {RELATIONS.get(relation, relation)} — {_name(con, obj)}"


def _parse(path: Path) -> dict:
    item = json.loads(path.read_text(encoding="utf-8"))
    if not (isinstance(item, dict) and isinstance(item.get("edge"), str) and EDGE_ID.fullmatch(item["edge"])
            and isinstance(item.get("what"), str) and item["what"] in WHAT
            and isinstance(item.get("note", ""), str) and isinstance(item.get("received_at"), str)
            and ("build" not in item or type(item["build"]) is int and item["build"] > 0)
            and dt.datetime.fromisoformat(item["received_at"]).tzinfo is not None):
        raise ValueError(f"{path.name}: не жалоба")
    return item


def messages(head: str, lines: list[str]) -> list[tuple[str, int]]:
    """Части сообщения и число строк в каждой: строки удаляются с диска только после отправки своей части."""
    out, current, n = [], head, 0
    for line in lines:
        line = line[:CHUNK - len(head) - 20]
        if n and len(current) + 1 + len(line) > CHUNK:
            out.append((current, n))
            current, n = head + " (продолжение)", 0
        current += "\n" + line
        n += 1
    return out + [(current, n)]


def _read_message(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"reports: не удалось прочитать outbox/{path.name}: {type(exc).__name__}", file=sys.stderr)
        return None


def _send_outbox(outbox: Path, send: Callable[[str], bool]) -> int:
    """Отправляет ожидающие строки; возвращает, сколько осталось неотправленными (дошлёт следующий прогон)."""
    pending = sorted(outbox.glob("*.txt"))
    if not pending:
        return 0
    ready = [(path, line) for path in pending if (line := _read_message(path)) is not None]
    done, deadline = 0, clock.monotonic() + DELIVERY_SECONDS
    for text, n in messages(f"brands: сообщения об ошибках на сайте — {len(ready)}",
                            [line for _, line in ready]):
        if not n or clock.monotonic() >= deadline or not send(text):
            break
        for path, _ in ready[done:done + n]:
            path.unlink()
        done += n
    return len(pending) - done


def _deliver_private(outbox: Path) -> int:
    unsent = 0
    matrix_enabled = notify.matrix_enabled()
    telegram_available, matrix_available = True, matrix_enabled
    deadline = clock.monotonic() + DELIVERY_SECONDS
    for path in sorted(outbox.glob("*.txt")):
        line = _read_message(path)
        if line is None:
            unsent += 1
            continue
        text = f"brands: сообщение об ошибке\n{line}"
        telegram = path.with_suffix(".telegram")
        matrix = path.with_suffix(".matrix")
        if telegram_available and not telegram.exists() and clock.monotonic() < deadline:
            telegram_available = notify.send_telegram(text, echo=False)
            if telegram_available:
                telegram.touch()
        if matrix_available and not matrix.exists() and clock.monotonic() < deadline:
            matrix_available = notify.send_matrix(text, delivery_id=f"report-{path.stem}")
            if matrix_available:
                matrix.touch()
        if telegram.exists() and (matrix.exists() or not matrix_enabled):
            path.unlink()
            telegram.unlink(missing_ok=True)
            matrix.unlink(missing_ok=True)
        else:
            unsent += 1
    return unsent


@contextmanager
def queue_lock(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / ".queue-lock.sqlite", timeout=30)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def run(con: sqlite3.Connection, settings, *, runner: Callable = subprocess.run,
        send: Callable[[str], bool] | None = None) -> dict[str, int]:
    with queue_lock(settings.reports_dir):
        return _run(con, settings, runner, send)


def _run(con, settings, runner, send) -> dict[str, int]:
    counts = {"reports": 0, "stale": 0, "errors": 0, "unsent": 0}
    source = settings.site.reports_source
    if not source:
        print("reports: [site] reports_source пуст — забор жалоб пропущен", file=sys.stderr)
    inbox, bad, outbox = (settings.reports_dir / name for name in ("inbox", "bad", "outbox"))
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)
    try:
        if source:
            if not source.partition(":")[2].strip("/.~ "):
                raise ValueError("reports_source должен указывать подкаталог (deploy@example.invalid:new/)")
            runner(pull_command(settings.site, secret("REPORTS_SSH_KEY"), inbox), check=True, timeout=300)
    except (subprocess.SubprocessError, OSError, MissingSecret, ValueError) as exc:
        # сервер сайта недоступен: забранное раньше и строки в outbox всё равно разбираются и уходят владельцу
        print(f"reports: rsync не забрал жалобы: {type(exc).__name__}: {exc}", file=sys.stderr)
        counts["errors"] += 1
    keys_by_build = {}
    published = store.meta_get(con, "published_site_build")
    for path in sorted(inbox.glob("*.json")):
        if con.execute("SELECT 1 FROM report_file WHERE name = ?", (path.name,)).fetchone():
            path.unlink()  # предыдущий запуск уже зафиксировал жалобу и outbox, но не успел удалить inbox
            continue
        try:
            item = _parse(path)
        except OSError:
            counts["errors"] += 1
            continue
        except ValueError:
            bad.mkdir(parents=True, exist_ok=True)
            dest = bad / path.name
            if dest.exists():
                dest = bad / f"{path.stem}-{uuid.uuid4().hex}{path.suffix}"
            shutil.move(path, dest)
            counts["errors"] += 1
            continue
        build = item.get("build", int(published) if published else None)
        if build not in keys_by_build:
            keys_by_build[build] = edge_keys(con, build)
        key, now = keys_by_build[build].get(item["edge"]), clock.now_iso()
        what = describe(con, key) if key else f"звено {item['edge']} (в выкладке его уже нет)"
        note = item.get("note", "").strip()
        line = f"• {what} — {WHAT[item['what']]}" + (f": {note}" if note else "")
        # Строка сообщения ждёт отправки в outbox/ (только на диске, в базу не идёт). Она пишется до COMMIT, файл из
        # inbox удаляется после: сбой до COMMIT — повтор с нуля (outbox перезапишется тем же именем), сбой между
        # COMMIT и удалением — квитанция report_file не даст записать жалобу повторно.
        with tx(con):
            cursor = con.execute("INSERT INTO report(edge_id, edge_key, what, received_at, pulled_at, status) "
                                 "VALUES (?, ?, ?, ?, ?, ?)",
                                 (item["edge"], key, item["what"], item["received_at"], now,
                                  "queued" if key else "stale"))
            con.execute("INSERT INTO report_file(name, report_id) VALUES (?, ?)", (path.name, cursor.lastrowid))
            if key:  # ещё не проверенное звено сохраняет место в очереди, проверенное встаёт в неё заново
                store.enqueue_recheck(con, key, now)
            tmp = outbox / f".{path.stem}.tmp"
            tmp.write_text(line, encoding="utf-8")
            tmp.replace(outbox / f"{path.stem}.txt")
        path.unlink()
        counts["reports" if key else "stale"] += 1
    remaining = list(outbox.glob("*.txt"))
    if remaining:
        oldest = dt.datetime.fromtimestamp(min(p.stat().st_mtime for p in remaining), dt.timezone.utc)
        age = max(0, (clock.now() - oldest).days)
        if age >= 1:
            problems.report(settings, "reports:delivery", "Жалобы ожидают доставки",
                            f"В очереди {len(remaining)} сообщений, старейшее ждёт {age} суток.",
                            "Проверить отправку в Telegram и Matrix.")
    counts["unsent"] = _send_outbox(outbox, send) if send is not None else _deliver_private(outbox)
    if not counts["unsent"]:
        problems.clear(settings, "reports:delivery")
    return counts


def status(con: sqlite3.Connection, directory: Path) -> dict:
    now = clock.now()

    def age(when: dt.datetime | None) -> int | None:
        return max(0, int((now - when).total_seconds())) if when else None

    incoming = sorted((directory / "inbox").glob("*.json"))
    outgoing = sorted((directory / "outbox").glob("*.txt"))

    def oldest(files: list[Path]) -> int | None:
        times = []
        for path in files:
            try:
                times.append(path.stat().st_mtime)
            except FileNotFoundError:
                continue
        return age(dt.datetime.fromtimestamp(min(times), dt.timezone.utc)) if times else None

    pending, first = con.execute("SELECT COUNT(*), MIN(requested_at) FROM recheck WHERE done_at IS NULL").fetchone()
    processed = con.execute("SELECT COUNT(*) FROM report WHERE pulled_at >= ?", (clock.days_ago_iso(7),)).fetchone()[0]
    totals = dict(con.execute("SELECT result, count(*) FROM recheck_history WHERE done_at >= ? GROUP BY result",
                              (clock.days_ago_iso(7),)))
    verified = totals.get("confirmed", 0) + totals.get("refuted", 0)
    waiting, published, since = con.execute(
        "SELECT count(*) - count(published_build), count(published_build), "
        "min(CASE WHEN published_build IS NULL THEN received_at END) FROM recheck_publication").fetchone()
    corrections = [dict(row) for row in con.execute(
        "SELECT p.id, p.edge_key, p.received_at, p.corrected, p.published_build, p.published_at, c.id AS change_id "
        "FROM recheck_publication p LEFT JOIN change_log c ON c.build_id = p.published_build "
        "AND c.entity = 'edge:' || p.edge_key ORDER BY p.published_build IS NOT NULL, p.id DESC LIMIT 50")]
    latest = []
    for step, finished, message in con.execute(
            "SELECT step, finished_at, message FROM step_run WHERE step IN ('reports', 'recheck') "
            "AND status IN ('ok', 'partial') AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 10"):
        counts = json.loads(message or "{}")
        latest.append({"step": step, "finished_at": finished, "counts": {
            key: counts[key] for key in ("reports", "stale", "unsent", "errors", "edges", "confirmed", "refuted",
                                         "unavailable", "stopped")
            if type(counts.get(key)) is int}})
    return {"inbox": len(incoming), "inbox_oldest_seconds": oldest(incoming),
            "outbox": len(outgoing), "outbox_oldest_seconds": oldest(outgoing),
            "telegram_pending": sum(not p.with_suffix(".telegram").is_file() for p in outgoing),
            "matrix_pending": sum(not p.with_suffix(".matrix").is_file() for p in outgoing) if notify.matrix_enabled() else 0,
            "rechecks_pending": pending, "recheck_oldest_seconds": age(dt.datetime.fromisoformat(first)) if first else None,
            "recheck_notices": con.execute("SELECT COUNT(*) FROM recheck_notice").fetchone()[0],
            "corrections_pending": waiting, "corrections_published": published, "corrections": corrections,
            "correction_oldest_seconds": age(dt.datetime.fromisoformat(since)) if since else None,
            "attempts_last_7_days": sum(totals.values()), "unavailable_last_7_days": totals.get("unavailable", 0),
            "processed_last_7_days": processed, "verified_last_7_days": verified, "recent_runs": latest}
