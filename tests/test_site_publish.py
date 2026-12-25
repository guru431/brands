import dataclasses

import pytest

from brands.config import MissingSecret
from brands.site import publish


def test_rsync_command(settings):
    site = dataclasses.replace(settings.site, publish_target="deploy@example.invalid:public/")
    cmd = publish.command(site, "/home/deploy/.ssh/ktovladeet_publish")
    # --delete-delay: лишнее удаляется после переименования (--delay-updates), а не до него — сайт не остаётся
    # без файлов посреди выкладки
    assert cmd[:5] == ["rsync", "-rltp", "--chmod=D755,F644", "--delete-delay", "--delay-updates"]
    # IdentitiesOnly: ключ из ssh-agent (без ограничения rrsync) не должен подменить ключ выкладки
    assert cmd[5] == "-e" and cmd[6] == ("ssh -i /home/deploy/.ssh/ktovladeet_publish -p 22 -o BatchMode=yes "
                                         "-o IdentitiesOnly=yes -o ConnectTimeout=30 "
                                         "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/brands/known_hosts")
    assert cmd[7:9] == ["--exclude=/publish-manifest.json", "--"]
    assert cmd[-2].endswith("/site/") and cmd[-1] == "deploy@example.invalid:public/"
    assert "-i '/home/u c/key' -p" in publish.command(site, "/home/u c/key")[6]  # путь с пробелом — в кавычках


@pytest.mark.parametrize("target", ["host:public/..", "host:/var", "deploy@example.invalid:", "deploy@example.invalid:/", "deploy@example.invalid:.", "deploy@example.invalid:~", "deploy@example.invalid:./"])
def test_publish_refuses_target_without_subdirectory(settings, monkeypatch, target):
    """Без подкаталога rsync --delete при ключе без rrsync ушёл бы в домашний каталог на сервере сайта и стёр его."""
    site = dataclasses.replace(settings.site, publish_target=target)
    site.out_dir.mkdir(parents=True)
    (site.out_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setenv("SITE_SSH_KEY", "/k")
    with pytest.raises(ValueError, match="подкаталог"):
        publish.run(site, runner=lambda *a, **kw: pytest.fail("rsync не должен вызываться"))


def test_publish_runs_rsync(settings, site_out, monkeypatch):
    site = dataclasses.replace(settings.site, out_dir=site_out, public=False, contact_email="",
                               publish_target="deploy@example.invalid:public/")
    monkeypatch.setenv("SITE_SSH_KEY", "/k")
    calls = []
    assert publish.run(site, runner=lambda cmd, **kw: calls.append((cmd, kw)))["published"] == 1
    (cmd, kw), = calls
    assert cmd[0] == "rsync" and kw == {"check": True, "timeout": 600}


def test_publish_without_target_is_skipped(settings, capsys):
    site = dataclasses.replace(settings.site, publish_target="")
    assert publish.run(site, runner=lambda *a, **kw: pytest.fail("rsync не должен вызываться")) == {"published": 0}
    assert "publish_target пуст" in capsys.readouterr().err


def test_publish_without_key_fails(settings, site_out, monkeypatch):
    site = dataclasses.replace(settings.site, out_dir=site_out, public=False, contact_email="",
                               publish_target="deploy@example.invalid:public/")
    monkeypatch.delenv("SITE_SSH_KEY", raising=False)
    with pytest.raises(MissingSecret, match="SITE_SSH_KEY"):
        publish.run(site, runner=lambda *a, **kw: pytest.fail("rsync не должен вызываться"))


def test_publish_needs_built_site(settings):
    site = dataclasses.replace(settings.site, publish_target="deploy@example.invalid:public/")
    site.out_dir.mkdir(parents=True)
    (site.out_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="brands site"):
        publish.run(site, runner=lambda *a, **kw: None)


def test_publish_refuses_a_build_in_the_wrong_access_mode(settings, site_out):
    site = dataclasses.replace(settings.site, out_dir=site_out, public=True, publish_target="deploy@example.invalid:public/")
    with pytest.raises(ValueError, match="текущим настройкам"):
        publish.run(site, runner=lambda *a, **kw: pytest.fail("rsync не должен вызываться"))
