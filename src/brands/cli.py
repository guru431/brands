"""Точка входа: python -m brands <команда>."""
from __future__ import annotations

import argparse
import os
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

    def close(self) -> None:
        for value in reversed(list(self._cache.values())):
            close = getattr(value, "close", None)
            if close:
                close()


def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="brands")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, (_, help_text, configure) in _COMMANDS.items():
        sp = sub.add_parser(name, help=help_text)
        if configure:
            configure(sp)
    return parser


def main(argv: list[str] | None = None) -> int:
    if not os.environ.get("BRANDS_NO_DOTENV"):
        load_env_file(config.ROOT / ".env")
    args = build_parser().parse_args(argv)
    fn = _COMMANDS[args.cmd][0]
    ctx = Ctx(config.load())
    try:
        return int(fn(ctx, args) or 0)
    finally:
        ctx.close()


@command("check-config", "проверить конфиг и показать пути")
def cmd_check_config(ctx: Ctx, args) -> int:
    s = ctx.settings
    print(f"db={s.db_path}")
    print(f"cache={s.cache_dir}")
    print(f"export={s.export_dir}")
    print(f"categories={len(s.categories)}")
    return 0
