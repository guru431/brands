"""Выкладка собранного сайта на сервере сайта: rsync поверх SSH; на сервере сайта ключ ограничен rrsync каталогом сайта."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from brands.config import SiteSettings, secret, ssh_command, validate_remote
from brands.persons import find_leaks

MANIFEST = "publish-manifest.json"
REQUIRED = {".htaccess", "index.html", "404.html", "robots.txt", "sitemap.xml", "search.json", "report.php",
            "report/ids.txt", "report/thanks/index.html", "explore/data.json", "scan/brands.json",
            "map/index.json", "data/manifest.json"}


def _inventory(out: Path) -> dict[str, str]:
    files = {}
    for path in sorted(out.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"выкладка: символическая ссылка {path.relative_to(out)}")
        if path.is_file() and path != out / MANIFEST:
            with path.open("rb") as stream:
                files[path.relative_to(out).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return files


def _build_settings(site: SiteSettings) -> dict:
    return {"public": site.public, "base_url": site.base_url, "contact_email": site.contact_email,
            "htpasswd_path": site.htpasswd_path}


def write_manifest(out: Path, site: SiteSettings, data_build: int) -> None:
    (out / MANIFEST).write_text(json.dumps({"public": site.public, "settings": _build_settings(site),
                                           "build": data_build, "files": _inventory(out)},
                                           sort_keys=True), encoding="utf-8")


def verify(site: SiteSettings) -> int:
    out = site.out_dir
    try:
        manifest = json.loads((out / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"нет готовой сборки сайта в {out}: сначала python -m brands site") from exc
    actual = _inventory(out)
    if not REQUIRED <= actual.keys() or actual != manifest.get("files"):
        raise ValueError("выкладка: содержимое сайта не совпадает с паспортом готовой сборки")
    if (manifest.get("public") is not site.public or manifest.get("settings") != _build_settings(site)
            or type(manifest.get("build")) is not int):
        raise ValueError("выкладка: паспорт сайта не соответствует текущим настройкам")
    for name in actual:
        if name.endswith((".json", ".csv")):
            with (out / name).open(encoding="utf-8") as stream:
                if find_leaks(stream):
                    raise ValueError(f"выкладка остановлена, возможный ИНН физлица в {name}")
    access = set((out / ".htaccess").read_text(encoding="utf-8").splitlines())
    if not {"Options -Indexes", "Require all denied"} <= access:
        raise ValueError("выкладка требует новой сборки с защитой служебных файлов")
    private = {"AuthType Basic", f"AuthUserFile {site.htpasswd_path}", "Require valid-user",
               'Header always set X-Robots-Tag "noindex, nofollow"'}
    if (site.public and any(line.startswith(("AuthType ", "AuthUserFile ", "Require valid-user")) for line in access)
            or not site.public and (not site.htpasswd_path or not private <= access)):
        raise ValueError("выкладка: правила доступа не соответствуют текущим настройкам")
    return manifest["build"]


def command(site: SiteSettings, key_path: str) -> list[str]:
    """Права задаются явно (каталоги 755, файлы 644): Apache на сервере сайта читает файлы как www-data.
    IdentitiesOnly: ключ из ssh-agent не подменяет ключ выкладки, ограниченный на сервере сайта rrsync.
    --delete-delay: лишнее удаляется после переименования новых файлов (--delay-updates), а не до него."""
    ssh = ssh_command(site, key_path)
    return ["rsync", "-rltp", "--chmod=D755,F644", "--delete-delay", "--delay-updates", "-e", ssh,
            "--exclude=/publish-manifest.json", "--", f"{site.out_dir.as_posix()}/",
            validate_remote(site.publish_target, "publish_target")]


def run(site: SiteSettings, runner: Callable = subprocess.run) -> dict[str, int]:
    if not site.publish_target:
        print("publish: [site] publish_target пуст — выкладка пропущена", file=sys.stderr)
        return {"published": 0}
    validate_remote(site.publish_target, "publish_target")
    build = verify(site)
    runner(command(site, secret("SITE_SSH_KEY")), check=True, timeout=600)
    return {"published": 1, "build": build}
