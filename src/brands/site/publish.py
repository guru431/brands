"""Выкладка собранного сайта на example.invalid: rsync поверх SSH; на example.invalid ключ ограничен rrsync каталогом сайта."""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

from brands.config import SiteSettings, secret


def command(site: SiteSettings, key_path: str) -> list[str]:
    """Права задаются явно (каталоги 755, файлы 644): Apache на example.invalid читает файлы как www-data."""
    ssh = f"ssh -i {key_path} -p {site.publish_port} -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    return ["rsync", "-rltp", "--chmod=D755,F644", "--delete", "--delay-updates", "-e", ssh,
            f"{site.out_dir.as_posix()}/", site.publish_target]


def run(site: SiteSettings, runner: Callable = subprocess.run) -> dict[str, int]:
    if not site.publish_target:
        print("publish: [site] publish_target пуст — выкладка пропущена", file=sys.stderr)
        return {"published": 0}
    if not (site.out_dir / "index.html").is_file():
        raise FileNotFoundError(f"нет собранного сайта в {site.out_dir}: сначала python -m brands site")
    runner(command(site, secret("SITE_SSH_KEY")), check=True, timeout=600)
    return {"published": 1}
