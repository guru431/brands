"""Жалобы с сайта (спецификация 2б, 7.3–7.4): забор файлов с example.invalid (rsync), строки report, очередь recheck,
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
from pathlib import Path

from brands import clock, notify, resolve
from brands.config import SiteSettings, secret
from brands.db import tx
from brands.site.text import END_LABELS

WHAT = {"owner": "владелец указан неверно", "share": "неверная доля", "ended": "связь прекращена",
        "renamed": "компания ликвидирована или переименована", "other": "другое"}
RELATIONS = {"owner": "владелец", "holder": "правообладатель", "manufacturer": "производитель",
             "uses_trademark": "товарный знак", "chain_end": "дальше"}
CHUNK = 3500  # notify.send обрезает на 4000 — длинный список уходит несколькими сообщениями
EDGE_ID = re.compile(r"[0-9a-f]{16}")


def pull_command(site: SiteSettings, key_path: str, inbox: Path) -> list[str]:
    """--remove-source-files: забранное удаляется на example.invalid; --exclude='.*' — соль, счётчики и недописанные файлы."""
    ssh = (f"ssh -i {shlex.quote(key_path)} -p {site.publish_port} -o BatchMode=yes -o IdentitiesOnly=yes "
           f"-o ConnectTimeout=30 -o StrictHostKeyChecking=accept-new")
    return ["rsync", "-rt", "--remove-source-files", "--exclude=.*", "-e", ssh, site.reports_source,
            f"{inbox.as_posix()}/"]


def edge_keys(con: sqlite3.Connection) -> dict[str, str]:
    """id звена (как на сайте) → «субъект|отношение|объект» по последней принятой сборке."""
    build_id = resolve.latest_ok_build(con)
    if build_id is None:
        return {}
    rows = con.execute("SELECT subject, relation, object FROM published_edge WHERE build_id = ?", (build_id,))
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


def _send_outbox(outbox: Path, send: Callable[[str], bool]) -> int:
    """Отправляет ожидающие строки; возвращает, сколько осталось неотправленными (дошлёт следующий прогон)."""
    pending = sorted(outbox.glob("*.txt"))
    if not pending:
        return 0
    done = 0
    for text, n in messages(f"brands: сообщения об ошибках на сайте — {len(pending)}",
                            [p.read_text(encoding="utf-8") for p in pending]):
        if not send(text):
            break
        for path in pending[done:done + n]:
            path.unlink()
        done += n
    return len(pending) - done


def _send_private(text: str) -> bool:
    """В тексте пояснения посетителей: при сбое (а outbox повторяет каждую ночь) они не идут в журнал systemd."""
    return notify.send(text, echo=False)


def run(con: sqlite3.Connection, settings, *, runner: Callable = subprocess.run,
        send: Callable[[str], bool] = _send_private) -> dict[str, int]:
    counts = {"reports": 0, "stale": 0, "errors": 0, "unsent": 0}
    if not settings.site.reports_source:
        print("reports: [site] reports_source пуст — забор жалоб пропущен", file=sys.stderr)
        return counts
    if not settings.site.reports_source.partition(":")[2].strip("/.~ "):
        raise ValueError(f"[site] reports_source должен указывать подкаталог (deploy:new/), а не корень: "
                         f"{settings.site.reports_source!r} — иначе --remove-source-files при ключе без rrsync "
                         "заберёт и удалит домашний каталог")
    inbox, bad, outbox = (settings.reports_dir / name for name in ("inbox", "bad", "outbox"))
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)
    try:
        runner(pull_command(settings.site, secret("REPORTS_SSH_KEY"), inbox), check=True, timeout=300)
    except (subprocess.SubprocessError, OSError) as exc:
        # example.invalid недоступен: забранное раньше и строки в outbox всё равно разбираются и уходят владельцу
        print(f"reports: rsync не забрал жалобы: {type(exc).__name__}: {exc}", file=sys.stderr)
        counts["errors"] += 1
    keys = edge_keys(con)
    for path in sorted(inbox.glob("*.json")):
        if con.execute("SELECT 1 FROM report_file WHERE name = ?", (path.name,)).fetchone():
            path.unlink()  # предыдущий запуск уже зафиксировал жалобу и outbox, но не успел удалить inbox
            continue
        try:
            item = _parse(path)
        except Exception:  # любой сбой разбора — в bad/, иначе файл застрянет в inbox и будет ронять каждый прогон
            bad.mkdir(parents=True, exist_ok=True)
            dest = bad / path.name
            if dest.exists():
                dest = bad / f"{path.stem}-{uuid.uuid4().hex}{path.suffix}"
            shutil.move(path, dest)
            counts["errors"] += 1
            continue
        key, now = keys.get(item["edge"]), clock.now_iso()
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
                con.execute("INSERT INTO recheck(edge_key, requested_at) VALUES (?, ?) ON CONFLICT(edge_key) DO "
                            "UPDATE SET requested_at = excluded.requested_at, done_at = NULL, result = NULL "
                            "WHERE recheck.done_at IS NOT NULL", (key, now))
            tmp = outbox / f".{path.stem}.tmp"
            tmp.write_text(line, encoding="utf-8")
            tmp.replace(outbox / f"{path.stem}.txt")
        path.unlink()
        counts["reports" if key else "stale"] += 1
    counts["unsent"] = _send_outbox(outbox, send)
    return counts
