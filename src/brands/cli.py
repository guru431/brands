"""Точка входа: python -m brands <команда>."""
from __future__ import annotations

import argparse
import os
import re
import signal
from collections.abc import Callable
from pathlib import Path

from brands import config

_COMMANDS: dict[str, tuple[Callable, str, Callable | None]] = {}


def command(name: str, help: str, configure: Callable[[argparse.ArgumentParser], None] | None = None):
    def deco(fn):
        _COMMANDS[name] = (fn, help, configure)
        return fn
    return deco


class Ctx:
    """Зависимости команды: создаются при первом обращении и закрываются в close()."""

    def __init__(self, settings: config.Settings):
        self.settings = settings
        self._cache: dict[str, object] = {}

    def get(self, key: str, factory: Callable[[], object]):
        if key not in self._cache:
            self._cache[key] = factory()
        return self._cache[key]

    @property
    def con(self):
        from brands import db

        def make():
            connection = db.connect(self.settings.db_path)
            db.seed(connection, self.settings)
            return connection
        return self.get("con", make)

    @property
    def read_con(self):
        from brands.db import read_only

        return self.get("read_con", lambda: read_only(self.settings.db_path))

    @property
    def http(self):
        from brands.http import Http

        return self.get("http", lambda: Http(self.settings.cache_dir, self.settings.host_intervals))

    @property
    def llm(self):
        from brands.llm import from_env

        return self.get("llm", lambda: from_env(self.http))

    @property
    def egrul(self):
        from brands.sources.egrul import Egrul

        return self.get("egrul", lambda: Egrul(self.http, limit=self.settings.egrul_daily_limit))

    @property
    def gleif(self):
        from brands.sources.gleif import Gleif

        return self.get("gleif", lambda: Gleif(self.http))

    @property
    def girbo(self):
        from brands.sources.girbo import Girbo

        return self.get("girbo", lambda: Girbo(self.http))

    def close(self) -> None:
        for value in reversed(list(self._cache.values())):
            close = getattr(value, "close", None)
            if close:
                close()


def load_env_file(path: Path) -> None:
    """KEY=value из .env рабочей машины (на debian окружение даёт EnvironmentFile юнита): префикс export допустим,
    в кавычках раскрываются escape-последовательности, без кавычек — до « #» (комментарий в строке).
    Незакрытые кавычки и текст после них — ошибка без вывода значения секрета."""
    if not path.is_file():
        return
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if value[:1] in ("'", '"'):
            quote = value[0]
            match = re.fullmatch(rf"{quote}((?:\\.|[^{quote}\\])*){quote}\s*(?:#.*)?", value)
            if match is None:
                raise ValueError(f"{path.name}:{line_no}: неверные кавычки в .env")
            escapes = {"\\": "\\", quote: quote}
            if quote == '"':
                escapes.update({"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "a": "\a",
                                "'": "'"})
            value = re.sub(r"\\(.)", lambda m: escapes.get(m[1], m[0]), match[1])
        else:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="brands")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, (_, help_text, configure) in _COMMANDS.items():
        sp = sub.add_parser(name, help=help_text)
        if configure:
            configure(sp)
    return parser


def _terminate(signum, frame) -> None:
    """SIGTERM (systemctl stop, таймаут юнита) — обычный выход: with и finally выполняются, временный каталог с PDF
    пояснений ГИР БО удаляется. От SIGKILL и OOM защищает PrivateTmp юнитов."""
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _terminate)
    args = build_parser().parse_args(argv)
    if args.cmd == "notify-failure":
        return cmd_notify_failure(None, args)
    if args.cmd == "restore-check":
        return cmd_restore_check(None, args)
    if not os.environ.get("BRANDS_NO_DOTENV"):
        load_env_file(config.ROOT / ".env")
    fn = _COMMANDS[args.cmd][0]
    ctx = Ctx(config.load(require_remote=not getattr(args, "offline", False)))
    try:
        return int(fn(ctx, args) or 0)
    finally:
        ctx.close()


@command("health", "показать состояние конвейера в JSON")
def cmd_health(ctx, args):
    import json
    from brands.health import status

    print(json.dumps(status(ctx.read_con, ctx.settings), ensure_ascii=False, indent=2))


@command("check-db", "проверить ссылки, декларации и очередь без изменения базы")
def cmd_check_db(ctx, args):
    import json
    from brands.health import check_db

    errors = check_db(ctx.read_con, ctx.settings)
    print(json.dumps(errors, ensure_ascii=False, indent=2))
    return int(bool(errors))


@command("close-stale-runs", "закрыть незавершённые запуски старше 13 часов")
def cmd_close_stale_runs(ctx, args):
    from brands.health import close_stale

    print(f"closed={close_stale(ctx.con)}")


@command("check-config", "проверить конфиг и показать пути",
         configure=lambda p: (p.add_argument("--strict", action="store_true", help="проверить зависимости Debian"),
                              p.add_argument("--offline", action="store_true", help="без адреса SSH из окружения")))
def cmd_check_config(ctx: Ctx, args) -> int:
    import sys

    from brands import owner_pages

    s = ctx.settings
    print(f"db={s.db_path}")
    print(f"cache={s.cache_dir}")
    print(f"export={s.export_dir}")
    print(f"declarations={s.declarations_path}")
    print(f"site={s.site.out_dir} public={s.site.public}")
    print(f"categories={len(s.categories)}")
    import shutil

    from brands import ocr

    missing = ocr.tools_missing()
    print("ocr=ok" if not missing else "ocr=нет: " + ", ".join(missing))
    seven_zip = bool(shutil.which("7z"))
    print("7z=ok" if seven_zip else "7z=нет")  # шаг declarations
    try:
        pages = owner_pages.load(s.owner_pages_path)
    except owner_pages.OwnerPagesError as exc:
        print(f"{s.owner_pages_path}: {exc}", file=sys.stderr)
        return 1
    print(f"owner_pages={len(pages)}")
    from brands import migrations

    version = migrations.version(ctx.read_con) if s.db_path.is_file() else 0
    print(f"schema_actual={version} schema_required={migrations.VERSION}")
    if not s.site.public and not s.site.htpasswd_path:
        missing.append("htpasswd_path")
    if s.site.publish_target or s.site.reports_source or s.site.remote_configured:
        missing.extend(tool for tool in ("ssh", "rsync") if not shutil.which(tool))
    if missing:
        print("Недостающие зависимости: " + ", ".join(missing), file=sys.stderr)
    return int(args.strict and (bool(missing) or not seven_zip or version > migrations.VERSION))


def _egrul_card_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("inn")
    p.add_argument("--headers", action="store_true", help="только заголовки разделов выписки — проверка вёрстки")


@command("egrul-card", "выписка ЕГРЮЛ по ИНН: разобранная карточка без физлиц", configure=_egrul_card_args)
def cmd_egrul_card(ctx: Ctx, args) -> int:
    from brands.sources import egrul

    text = ctx.egrul.extract_text(args.inn)
    if args.headers:
        print("\n".join(egrul.section_headers(text)))
    else:
        print(egrul.card_bytes(egrul.parse_extract(text, args.inn)).decode("utf-8"))
    return 0


def _egrul_search_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("query")
    p.add_argument("--region", default="", help="код региона egrul.nalog.ru, например 91")


@command("egrul-search", "поиск юрлиц в ЕГРЮЛ по названию (без руководителей)", configure=_egrul_search_args)
def cmd_egrul_search(ctx: Ctx, args) -> int:
    candidates, _ = ctx.egrul.search(args.query, region=args.region)
    for c in candidates:
        print(f"{c.inn}\t{'действует' if c.active else 'прекращено'}\t{c.region or '-'}\t{c.name_short or c.name_full}")
    return 0


@command("scrub-registry", "обезличить прежние записи правообладателей в зеркале Роспатента")
def cmd_scrub_registry(ctx, args):
    from brands.sources import rospatent

    print(f"redacted={rospatent.scrub_holders(ctx.con)}")


@command("scrub-cache", "одноразово: оставить в кеше карточек magnit.ru только поля товара, проверить кеш на утечки")
def cmd_scrub_cache(ctx: Ctx, args) -> int:
    """Карточки, закешированные до фильтра magnit.product_only, хранят отзывы с именами авторов: тело переписывается
    тем же фильтром (повторный запуск ничего не меняет). Затем find_leaks по всем телам кеша; найдено — код 1, в
    вывод идут адреса, но не сами числа."""
    import hashlib
    import json
    import sys

    from brands.fsutil import write_atomic
    from brands.persons import find_leaks
    from brands.sources import magnit

    counts = {"files": 0, "cards": 0, "rewritten": 0, "errors": 0}
    size = {"before": 0, "after": 0}
    leaky: list[str] = []
    for meta_path in sorted((ctx.settings.cache_dir / "http").rglob("*.json")):
        body_path = meta_path.with_suffix(".body")
        if not body_path.is_file():
            continue
        counts["files"] += 1
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict) or not isinstance(meta.get("url"), str) or not meta["url"]:
                raise ValueError("missing URL")
        except (OSError, ValueError) as exc:
            # Метаданные могли оборваться при записи; содержимое и ответ источника в журнал не идут.
            print(f"scrub-cache: {meta_path}: {type(exc).__name__}", file=sys.stderr)
            counts["errors"] += 1
            continue
        url = meta["url"]
        body = body_path.read_bytes()
        size["before"] += len(body)
        if url.startswith(magnit.BASE + "/catalog/") or (url.startswith(magnit.BASE + "/product/")
                                                        and magnit.unsafe_path(url)):
            meta_path.unlink()
            body_path.unlink()
            counts["rewritten"] += 1
            continue
        if url.startswith(magnit.BASE + "/product/"):
            counts["cards"] += 1
            clean = magnit.product_only(body)
            if clean != body:
                write_atomic(body_path, clean)
                if "sha256" in meta:  # иначе Http сочтёт тело чужим описанию и запросит карточку заново
                    write_atomic(meta_path, json.dumps({**meta, "sha256": hashlib.sha256(clean).hexdigest()})
                                 .encode("utf-8"))
                counts["rewritten"] += 1
                body = clean
        size["after"] += len(body)
        if find_leaks([body.decode("utf-8", errors="replace")]):
            leaky.append(url)
    print(" ".join(f"{k}={v}" for k, v in counts.items())
          + f" mb_before={size['before'] / 2**20:.1f} mb_after={size['after'] / 2**20:.1f} leaks={len(leaky)}")
    for url in leaky[:20]:
        print(f"leak: {url}")
    return 1 if leaky or counts["errors"] else 0


def run_step(ctx: Ctx, name: str, fn: Callable[[], dict]) -> int:
    """Запускает шаг с записью в журнал step_run. Ключ stopped в итогах → статус partial."""
    import json
    import sys

    from brands import store
    from brands.llm import LlmError

    run_id = store.start_step(ctx.con, name)
    try:
        counts = fn() or {}
    except SystemExit as exc:
        store.finish_step(ctx.con, run_id, "partial", json.dumps({"interrupted": True,
                                                                 "exit_code": exc.code if type(exc.code) is int else 1}))
        raise
    except Exception as exc:  # шаг упал — фиксируем и сообщаем, остальное решает вызывающий
        # в тексте ошибки шлюза LLM бывает ответ модели, а в нём — имена людей: в журнал идёт только тип
        detail = type(exc).__name__ if isinstance(exc, LlmError) else f"{type(exc).__name__}: {exc}"
        store.finish_step(ctx.con, run_id, "failed", detail)
        print(f"{name}: ошибка: {detail}", file=sys.stderr)
        return 1
    status = "partial" if counts.get("stopped") else "ok"
    message = json.dumps(counts, ensure_ascii=False, sort_keys=True)
    store.finish_step(ctx.con, run_id, status, message)
    print(f"{name}: {status} {message}")
    return 0


STEPS: dict[str, Callable[[Ctx], dict]] = {}


def step(name: str, help: str):
    """Шаг конвейера: функция fn(ctx) -> dict попадает в STEPS (для циклов) и в команду `python -m brands <name>`."""
    def deco(fn):
        STEPS[name] = fn
        command(name, help)(lambda ctx, args: run_step(ctx, name, lambda: fn(ctx)))
        return fn
    return deco


@command("init", "создать базу и заполнить справочники")
def cmd_init(ctx: Ctx, args) -> int:
    tables = ctx.con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0]
    print(f"db={ctx.settings.db_path} tables={tables}")
    return 0


@step("cache-maintenance", "проверить оставшиеся файлы HTTP и удалить устаревшие")
def step_cache_maintenance(ctx):
    from brands import problems

    counts = ctx.http.maintain(ctx.settings.cache_ttl_days)
    if counts["leaks"] or counts["errors"]:
        problems.report(ctx.settings, "cache:audit", "Нужна проверка кеша HTTP", str(counts),
                        "Проверить настройки фильтров и выполнить scrub-cache.")
    else:
        problems.clear(ctx.settings, "cache:audit")
    return counts


@step("rospatent", "загрузить свежий CSV реестра товарных знаков Роспатента")
def step_rospatent(ctx: Ctx) -> dict:
    from brands.sources import rospatent

    return rospatent.update(ctx.con, ctx.http, ctx.settings.cache_dir)


@step("shelf", "обойти категории «Магнита» из конфига: бренды и производители")
def step_shelf(ctx: Ctx) -> dict:
    from brands.steps import shelf

    return shelf.run(ctx.con, ctx.http, ctx.settings)


@step("declarations", "загрузить выпуски реестра деклараций Росаккредитации и сверить с ними производителей полки")
def step_declarations(ctx: Ctx) -> dict:
    from brands.steps import declarations

    return declarations.run(ctx.con, ctx.http, ctx.settings)


@step("manufacturers", "завести юрлица по ИНН из сверки с реестром деклараций и связать с ними бренды")
def step_manufacturers(ctx: Ctx) -> dict:
    from brands.steps import manufacturers

    return manufacturers.run(ctx.con, ctx.egrul, ctx.settings, gleif=ctx.gleif)


@step("owners", "пройти вверх по учредителям российских юрлиц (выписки ЕГРЮЛ)")
def step_owners(ctx: Ctx) -> dict:
    from brands.steps import owners

    return owners.run(ctx.con, ctx.egrul, ctx.settings)


@step("foreign", "найти материнские компании иностранных звеньев (GLEIF)")
def step_foreign(ctx: Ctx) -> dict:
    from brands.steps import foreign

    return foreign.run(ctx.con, ctx.gleif, ctx.settings)


@step("girbo", "акционеры АО из пояснений к годовой отчётности в ГИР БО (сканы — Tesseract)")
def step_girbo(ctx: Ctx) -> dict:
    from brands.steps import girbo, manufacturers

    return girbo.run(ctx.con, ctx.girbo, ctx.llm, ctx.settings,
                     resolve_ru=lambda name: manufacturers.exact_org(ctx.con, ctx.egrul, name))


@command("girbo-notes", "пояснения ГИР БО по ИНН: период, страницы, записи LLM — без записи в базу",
         configure=lambda p: p.add_argument("inn"))
def cmd_girbo_notes(ctx: Ctx, args) -> int:
    import sys

    from brands import ocr
    from brands.llm import LlmError
    from brands.sources.girbo import GirboError
    from brands.steps import girbo

    name = None
    if ctx.settings.db_path.is_file():  # команда не создаёт базу
        row = ctx.read_con.execute("SELECT name FROM org WHERE inn = ?", (args.inn,)).fetchone()
        name = row["name"] if row else None
    try:
        lines = girbo.describe(ctx.girbo, ctx.llm, ctx.settings, args.inn, name)
    except (GirboError, ocr.OcrError) as exc:
        print(f"{args.inn}: {exc}", file=sys.stderr)
        return 1
    except LlmError as exc:  # в сообщении бывает ответ модели — а в нём имена людей
        print(f"{args.inn}: LLM: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


@step("gaps", "дополнить оборванные цепочки владельцами со страниц из config/owner-pages.toml")
def step_gaps(ctx: Ctx) -> dict:
    from brands import owner_pages
    from brands.steps import gaps, manufacturers

    return gaps.run(ctx.con, ctx.http, ctx.llm, ctx.settings, owner_pages.load(ctx.settings.owner_pages_path),
                    resolve_ru=lambda name: manufacturers.exact_org(ctx.con, ctx.egrul, name))


def _queue_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--out", type=Path, help="записать отчёт и в этот файл (Markdown)")
    p.add_argument("--limit", type=int, help="строк в таблице очереди")


@command("owner-pages-queue", "очередь ручного пополнения owner-pages: открытые концы по свежим товарам полки",
         configure=_queue_args)
def cmd_owner_pages_queue(ctx: Ctx, args) -> int:
    import sys

    from brands import owner_queue

    if not ctx.settings.db_path.is_file():  # команда базу не создаёт
        print(f"{ctx.settings.db_path}: базы нет", file=sys.stderr)
        return 1
    text = owner_queue.render(ctx.read_con, ctx.settings, owner_queue.queue(ctx.read_con, ctx.settings), limit=args.limit)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def _page_try_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("org", help="id юрлица в базе: ru:<ИНН>, xx:…, nm:…, lei:…")
    p.add_argument("url")
    p.add_argument("--kind", required=True, help="company_report или press")
    p.add_argument("--pdf-pages", help="страницы PDF, например 3-5")
    p.add_argument("--text-from", help="строка, с которой читать длинный документ")
    p.add_argument("--own-site", action="store_true", help="страница на собственном сайте юрлица")
    p.add_argument("--subsidiary-name", help="группа, чей отчёт перечисляет юрлицо среди дочерних")
    p.add_argument("--subsidiary-country", help="страна группы, например CH")
    p.add_argument("--note", help="пояснение к записи")


@command("owner-page-try", "проверить новую запись owner-pages: формат, robots.txt, текст, LLM — без записи в базу",
         configure=_page_try_args)
def cmd_owner_page_try(ctx: Ctx, args) -> int:
    import sys

    from brands import owner_queue

    if not ctx.settings.db_path.is_file():
        print(f"{ctx.settings.db_path}: базы нет", file=sys.stderr)
        return 1
    record = {"org": args.org, "url": args.url, "kind": args.kind}
    for key, value in (("pdf_pages", args.pdf_pages), ("text_from", args.text_from), ("note", args.note)):
        if value is not None:
            record[key] = value
    if args.own_site:
        record["own_site"] = True
    if args.subsidiary_name is not None or args.subsidiary_country is not None:
        record["subsidiary_of"] = {"name": args.subsidiary_name or "", "country": args.subsidiary_country or ""}
    code, lines = owner_queue.try_page(ctx.read_con, ctx.http, ctx.llm, record)
    print("\n".join(lines), file=sys.stderr if code else sys.stdout)
    return code


def _owners(raw: str | None) -> str:
    import json

    return ", ".join(json.loads(raw)) if raw else "—"


def _resolve(ctx: Ctx, *, reviewed_build: int | None = None) -> dict:
    from brands import problems, resolve

    result = (resolve.run(ctx.con, ctx.settings) if reviewed_build is None else
              resolve.run(ctx.con, ctx.settings, reviewed_build=reviewed_build))
    if result.status == "held":
        # решение принимают по сменам верхнего владельца; добавленные звенья (их сотни) в запись не идут
        tops = [c for c in result.changes if c["entity"].startswith("top:")]
        shown = "; ".join(f"{c['entity'].removeprefix('top:brand:')}: {_owners(c['before'])} → {_owners(c['after'])}"
                          for c in tops[:15])
        problems.report(
            ctx.settings, "held", "Предохранитель остановил сборку — сайт показывает прошлую",
            f"Сборка {result.build_id}: верхний владелец сменился у {result.stats['ratio_top']:.0%} брендов, снято "
            f"{result.stats['ratio_removed']:.0%} связей (порог {ctx.settings.breaker_ratio:.0%}). Смен верхнего "
            f"владельца — {len(tops)}: {shown}{' …' if len(tops) > 15 else ''}.",
            f"Изменения — `change_log` сборки {result.build_id}. Верны — на debian "
            f"`python -m brands accept-held {result.build_id}`; "
            f"нет — исправить данные до следующей ночи.")
    else:
        problems.clear(ctx.settings, "held")
    return {"build": result.build_id, "status": result.status,
            **{key: value for key, value in result.stats.items() if key not in ("consolidated", "mark_status")}}


@step("resolve", "собрать опубликованные связи и верхних владельцев (с предохранителем)")
def step_resolve(ctx: Ctx) -> dict:
    return _resolve(ctx)


@command("accept-held", "принять проверенную остановленную сборку",
         configure=lambda p: p.add_argument("build_id", type=int))
def cmd_accept_held(ctx: Ctx, args) -> int:
    import json

    result = _resolve(ctx, reviewed_build=args.build_id)
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] != "ok")


@step("export", "выгрузить последнюю принятую сборку: JSON для сайта и датасет")
def step_export(ctx: Ctx) -> dict:
    from brands import export

    return export.run(ctx.con, ctx.settings)


@step("site", "собрать статический сайт из выгрузки")
def step_site(ctx: Ctx) -> dict:
    from brands.site import build

    return build.build(ctx.settings.export_dir, ctx.settings.site)


@step("publish", "выложить собранный сайт на сервер сайта (rsync)")
def step_publish(ctx: Ctx) -> dict:
    from brands import clock, store
    from brands.site import publish

    result = publish.run(ctx.settings.site)
    if result.get("published") and "build" in result:
        from brands.db import tx
        from brands.steps.recheck import record_publication

        with tx(ctx.con):
            previous = store.meta_get(ctx.con, "published_site_build")
            result["rechecks_published"] = record_publication(ctx.con, result["build"], int(previous) if previous else None)
            store.meta_set(ctx.con, "published_site_build", str(result["build"]))
            store.meta_set(ctx.con, "published_site_at", clock.now_iso())
    return result


@step("linkcheck", "проверить ссылки на статьи и отчёты, мёртвые заменить копией из Wayback")
def step_linkcheck(ctx: Ctx) -> dict:
    from brands import linkcheck

    return linkcheck.run(ctx.con, ctx.http)


@step("reports", "забрать сообщения об ошибках с сайта и поставить звенья на перепроверку")
def step_reports(ctx: Ctx) -> dict:
    from brands.steps import reports

    return reports.run(ctx.con, ctx.settings)


@command("reports-status", "показать состояние очередей жалоб и перепроверок")
def cmd_reports_status(ctx: Ctx, args) -> int:
    import json

    from brands.steps.reports import status

    print(json.dumps(status(ctx.read_con, ctx.settings.reports_dir), ensure_ascii=False, indent=2))
    return 0


def _declaration_explain_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("brand", help="идентификатор с адреса карточки /brand/<id>/")
    parser.add_argument("manufacturer", help="название с этикетки")


def _review_args(parser: argparse.ArgumentParser) -> None:
    _queue_args(parser)
    parser.add_argument("--build", type=int, help="номер остановленной сборки")


@command("review-priorities", "ранжировать спорные звенья по охвату полки", configure=_review_args)
def cmd_review_priorities(ctx: Ctx, args) -> int:
    from brands.owner_queue import review_build, review_priorities

    text = (review_build(ctx.read_con, ctx.settings, args.build, args.limit) if args.build is not None
            else review_priorities(ctx.read_con, ctx.settings, limit=args.limit))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


@command("restore-check", "проверить восстановление сайта и очереди из копии",
         configure=lambda p: p.add_argument("snapshot", type=Path))
def cmd_restore_check(ctx: Ctx, args) -> int:
    import json

    from brands.recovery import check

    print(json.dumps(check(args.snapshot), ensure_ascii=False))
    return 0


@command("backup-verified", "сделать и проверить резервную копию с ротацией")
def cmd_backup_verified(ctx, args):
    from brands import problems, recovery, store

    result = recovery.rotate(ctx.settings, Path(os.environ.get("BRANDS_CONFIG", config.DEFAULT_CONFIG)))
    store.meta_set(ctx.con, "backup_verified_at", result["checked_at"])
    problems.clear(ctx.settings, "unit:brands-backup.service", "schedule:backup")
    print(f"build={result['build']} checked_at={result['checked_at']}")


@command("backup", "создать согласованную локальную резервную копию",
         configure=lambda p: p.add_argument("snapshot", type=Path))
def cmd_backup(ctx: Ctx, args) -> int:
    from brands.recovery import capture

    snapshot = capture(args.snapshot, ctx.settings, Path(os.environ.get("BRANDS_CONFIG", config.DEFAULT_CONFIG)))
    print(f"Сборка {snapshot['build_id']}. Проверка: python -m brands restore-check \"{args.snapshot}\"")
    return 0


@command("declaration-explain", "объяснить результат сверки изготовителя с декларациями",
         configure=_declaration_explain_args)
def cmd_declaration_explain(ctx: Ctx, args) -> int:
    import json
    import sqlite3
    from contextlib import closing

    from brands.norm import org_query
    from brands.steps import declarations

    uri = ctx.settings.declarations_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as mirror:
        mirror.row_factory = sqlite3.Row
        result = declarations.explain(ctx.read_con, mirror, ctx.settings, args.brand, org_query(args.manufacturer))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _review_arguments(parser):
    parser.add_argument("--limit", type=int, default=20)
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument("--number", help="все зависимости от номера декларации")
    filters.add_argument("--origin", nargs=2, metavar=("BRAND", "LABEL"), help="исходная марка и этикетка")


@command("declaration-review", "показать совпадения деклараций по охвату полки", configure=_review_arguments)
def cmd_declaration_review(ctx: Ctx, args) -> int:
    import json

    from brands.norm import org_query
    from brands.steps.declarations import review

    origin = (args.origin[0], org_query(args.origin[1])) if args.origin else None
    print(json.dumps(review(ctx.read_con, args.limit, number=args.number, origin=origin), ensure_ascii=False, indent=2))
    return 0


@step("recheck", "срочно перепроверить звенья по сообщениям об ошибках")
def step_recheck(ctx: Ctx) -> dict:
    from brands.steps import recheck

    return recheck.run(ctx.con, ctx)


CYCLES = {
    "nightly": ("reports", "recheck", "manufacturers", "owners", "foreign", "resolve", "export", "site", "publish"),
    "weekly": ("girbo", "gaps", "linkcheck"),
    "monthly": ("rospatent", "shelf", "declarations", "cache-maintenance"),
}
# Шаг → шаг, без успеха которого он в цикле не запускается: упавшая сборка не выгружается и не выкладывается.
# Сборка held — успех resolve (код 0): выгрузка идёт с последней принятой. Остальные шаги друг от друга не зависят.
DEPENDS = {"export": "resolve", "site": "export", "publish": "site"}


def _week_of_errors(ctx: Ctx, step_name: str, days: int = 7) -> bool:
    """Источник недоступен неделю: последние прогоны шага подряд получали ошибки источника, и эта серия из 2+
    прогонов тянется не меньше `days - 1` суток (ночному шагу — 7 ночей, недельному — два воскресенья)."""
    import datetime as dt
    import json

    rows = ctx.con.execute("SELECT started_at, message FROM step_run WHERE step = ? AND status IN ('ok', 'partial') "
                           "ORDER BY id DESC LIMIT 60", (step_name,)).fetchall()

    def errors(message: str | None) -> int | None:
        try:
            counts = json.loads(message or "{}")
            if step_name == "girbo" and counts.get("orgs") == 0:
                return None
            return int(counts.get("errors", 0)) + int(counts.get("temporary", 0) if step_name == "linkcheck" else 0)
        except (ValueError, TypeError, AttributeError):
            return 0

    streak = []
    for started_at, message in rows:
        result = errors(message)
        if result is None:
            continue
        if result <= 0:
            break
        streak.append(dt.datetime.fromisoformat(started_at))
    return len(streak) >= 2 and streak[0] - streak[-1] >= dt.timedelta(days=days - 1)


def _egrul_recovery_check(ctx: Ctx) -> dict[str, int]:
    from brands.sources.egrul import EgrulError, EgrulLimit

    row = ctx.con.execute("SELECT inn FROM org WHERE kind = 'ru' AND status = 'active' AND inn IS NOT NULL "
                          "ORDER BY owners_checked_at DESC, id LIMIT 1").fetchone()
    if row is None:
        return {"checked": 0, "skipped": 1}
    try:
        ctx.egrul.company(row[0])  # проверка полного пути, без записи карточки и утверждений
    except EgrulLimit:
        return {"checked": 0, "stopped": 1}
    except EgrulError:
        return {"checked": 0, "errors": 1, "stopped": 1}
    return {"checked": 1}


def _record_egrul_health(ctx: Ctx) -> None:
    from brands import clock, problems, store
    from brands.sources.egrul import SERVICE_FAILURES_TO_STOP

    egrul = ctx._cache.get("egrul")
    if egrul is None:
        return
    if getattr(egrul, "captcha", False):
        since = store.meta_get(ctx.con, "egrul_captcha_since")
        if not since:
            store.meta_set(ctx.con, "egrul_captcha_since", clock.now_iso())
        elif since <= clock.days_ago_iso(6):
            problems.report(ctx.settings, "source:egrul-captcha", "ЕГРЮЛ: капча останавливает проверки",
                            f"Запросы останавливаются на капче с {since[:10]}.",
                            "Проверить форму на egrul.nalog.ru и возобновление очереди после восстановления.")
    elif egrul.succeeded and not egrul.failures:
        store.meta_set(ctx.con, "egrul_captcha_since", "")
        problems.clear(ctx.settings, "source:egrul-captcha")
    if egrul.failures >= SERVICE_FAILURES_TO_STOP:
        problems.report(ctx.settings, "source:egrul", "ЕГРЮЛ: сервис недоступен",
                        "Три сбоя сервиса подряд; дальнейшие запросы этого запуска остановлены. "
                        "Непроверенные юрлица сохранены для следующего запуска.",
                        "Проверить поиск в штатной форме egrul.nalog.ru. "
                        "После восстановления следующий цикл повторит необработанные юрлица.")
    elif egrul.succeeded and not egrul.failures:
        problems.clear(ctx.settings, "source:egrul")


@command("check-schedule", "проверить завершение циклов, принятие сборки и публикацию")
def cmd_check_schedule(ctx: Ctx, args) -> int:
    import datetime as dt

    from brands import clock, health, problems, store

    now = clock.now().astimezone(dt.timezone(dt.timedelta(hours=3)))
    day = now.date()
    sunday = day - dt.timedelta(days=(day.weekday() + 1) % 7)
    third = day.replace(day=3)
    if third > day:
        third = (third - dt.timedelta(days=3)).replace(day=3)
    checks = [
        ("backup", day, 0, 45, 2, dt.timedelta(days=1), store.meta_get(ctx.read_con, "backup_verified_at")),
        ("nightly", day, 3, 40, 4, dt.timedelta(days=1), store.meta_get(ctx.read_con, "cycle_completed:nightly")),
        ("weekly", sunday, 8, 0, 4, dt.timedelta(days=7), store.meta_get(ctx.read_con, "cycle_completed:weekly")),
        ("monthly", third, 12, 20, 12, None, store.meta_get(ctx.read_con, "cycle_completed:monthly")),
    ]
    latest = ctx.read_con.execute("SELECT MAX(created_at) FROM build WHERE status = 'ok'").fetchone()[0]
    checks.append(("build", day, 3, 40, 4, dt.timedelta(days=1), latest))
    if ctx.settings.site.publish_target:
        checks.append(("publish", day, 3, 40, 4, dt.timedelta(days=1),
                       store.meta_get(ctx.read_con, "published_site_at")))

    # В выпуске от 26.12.2026 сдвинулись weekly и monthly. До первого
    # нового срока проверяется ещё прежнее окно, в том числе в начале января.
    def window(name, date, hour, minute, hours):
        extra = 20
        if date < dt.date(2026, 12, 26) and name in ("weekly", "monthly"):
            hour, minute = (5, 10) if name == "weekly" else (4, 20)
            extra = 5
        start = dt.datetime.combine(date, dt.time(hour, minute), now.tzinfo)
        return start, start + dt.timedelta(hours=hours, minutes=extra)

    for name, date, hour, minute, hours, interval, observed in checks:
        start, deadline = window(name, date, hour, minute, hours)
        if now < deadline:
            older = date - interval if interval else (date.replace(day=1) - dt.timedelta(days=1)).replace(day=3)
            start, _ = window(name, older, hour, minute, hours)
        key = f"schedule:{name}"
        if observed and dt.datetime.fromisoformat(observed) >= start:
            problems.clear(ctx.settings, key)
        else:
            problems.report(ctx.settings, key, f"brands: просрочено завершение {name}",
                            f"Ожидался запуск {start:%d.%m.%Y %H:%M} МСК. Последнее завершение: {observed or 'нет записи'}.",
                            "Проверить таймеры, журнал systemd и последний принятый выпуск.")
    unfinished = ctx.read_con.execute("SELECT COUNT(*) FROM step_run WHERE status IS NULL AND started_at < ?",
                                      (clock.days_ago_iso(health.STALE_HOURS / 24),)).fetchone()[0]
    if unfinished:
        problems.report(ctx.settings, "schedule:unfinished", "brands: остались незакрытые запуски шагов",
                        f"Шагов без итога старше {health.STALE_HOURS} часов: {unfinished}.",
                        "Сверить step_run с журналом systemd и временем остановки процесса.")
    else:
        problems.clear(ctx.settings, "schedule:unfinished")
    problems.clear(ctx.settings, "unit:brands-schedule.service")
    return 0


def run_cycle(ctx: Ctx, name: str) -> int:
    from brands import clock, problems, store

    failed: list[str] = []
    skipped: list[str] = []  # не запускались и в step_run не пишутся: зависимость упала или сама пропущена
    for step_name in CYCLES[name]:
        dep = DEPENDS.get(step_name)
        if dep in failed or dep in skipped:
            skipped.append(step_name)
            print(f"{step_name}: пропущен — не прошёл {dep}")
        elif run_step(ctx, step_name, lambda step_name=step_name: STEPS[step_name](ctx)) != 0:
            failed.append(step_name)
    if failed:
        what = f"В последнем прогоне цикла {name} упали шаги {', '.join(failed)}"
        problems.report(ctx.settings, f"failed:{name}", f"brands {name}: падают шаги",
                        what + (f"; пропущены {', '.join(skipped)}." if skipped else "."),
                        f"Подробности — таблица step_run и `journalctl -u brands-{name}.service` на debian.")
    else:  # цикл прошёл без падений — юнит тоже завершился штатно
        problems.clear(ctx.settings, f"failed:{name}", f"unit:brands-{name}.service")
    noisy = [s for s in CYCLES[name] if s not in failed and s not in skipped and _week_of_errors(ctx, s)]
    if noisy:
        problems.report(ctx.settings, f"noisy:{name}", f"brands {name}: источник неделю отдаёт ошибки",
                        f"Шаги {', '.join(noisy)} неделю подряд получают ошибки источника.",
                        "Проверить доступность API и ключи.")
    else:
        problems.clear(ctx.settings, f"noisy:{name}")
    egrul = ctx._cache.get("egrul")
    if name == "nightly" and egrul is not None and not egrul.used and "source:egrul" in problems.load(ctx.settings):
        run_step(ctx, "egrul-health", lambda: _egrul_recovery_check(ctx))
    _record_egrul_health(ctx)
    if not failed:
        store.meta_set(ctx.con, f"cycle_completed:{name}", clock.now_iso())
    return 1 if failed else 0


for _cycle in CYCLES:
    command(_cycle, f"цикл: {', '.join(CYCLES[_cycle])}")(lambda ctx, args, _cycle=_cycle: run_cycle(ctx, _cycle))


@command("notify-failure", "записать в проблемы падение юнита systemd", configure=lambda p: p.add_argument("unit"))
def cmd_notify_failure(ctx: Ctx, args) -> int:
    from types import SimpleNamespace

    from brands import problems

    settings = ctx.settings if ctx else SimpleNamespace(db_path=config.failure_db_path())
    problems.report(settings, f"unit:{args.unit}", f"brands: юнит {args.unit} завершился с ошибкой",
                    f"Юнит {args.unit} завершился с ошибкой: упал шаг цикла, сам процесс или вышло время.",
                    f"Смотреть на debian: `journalctl -u {args.unit} -n 100`.")
    return 0
