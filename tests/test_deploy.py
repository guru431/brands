import re
from pathlib import Path

from brands import cli

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def test_units_call_existing_commands():
    units = list(DEPLOY.glob("*.service"))
    expected = {"brands-backup": "backup-verified", "brands-nightly": "nightly", "brands-weekly": "weekly", "brands-monthly": "monthly",
                "brands-failure@": "notify-failure", "brands-schedule": "check-schedule"}
    assert {unit.stem for unit in units} == set(expected)
    for unit in units:
        commands = re.findall(r"^ExecStart=/bin/bash /opt/brands/current/deploy/run\.sh ([\w-]+)(?: %i)?$",
                              unit.read_text(encoding="utf-8"), flags=re.M)
        assert commands == [expected[unit.stem]], unit.name
        assert commands[0] in cli._COMMANDS, unit.name


def test_units_that_read_notes_get_a_private_tmp():
    # PDF пояснений ГИР БО (ФИО) лежит во временном каталоге, пока идёт распознавание: при SIGKILL, таймауте юнита
    # и OOM его убирает только systemd — вместе с личным /tmp юнита. girbo — недельный цикл, recheck — ночной
    for name in ("brands-weekly.service", "brands-nightly.service", "brands-monthly.service"):
        assert "\nPrivateTmp=yes\n" in (DEPLOY / name).read_text(encoding="utf-8"), name


def test_every_timer_has_service():
    timers = list(DEPLOY.glob("*.timer"))
    assert len(timers) == 5
    for timer in timers:
        assert (DEPLOY / timer.name.replace(".timer", ".service")).is_file()


def test_deploy_files_are_lf_without_bom():
    for path in DEPLOY.rglob("*"):
        if not path.is_file() or path.suffix == ".pyc":
            continue
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw, path.name


def test_cycle_lock_and_sandbox():
    run = (DEPLOY / "run.sh").read_text(encoding="utf-8")
    assert "nightly|weekly|monthly|backup-verified" in run and "flock -x 9" in run
    assert "notify-failure" not in run and "check-schedule" not in run
    for service in DEPLOY.glob("*.service"):
        content = service.read_text(encoding="utf-8")
        for rule in ("UMask=0007", "ProtectSystem=strict", "NoNewPrivileges=yes", "ReadWritePaths=/opt/brands/data"):
            assert rule in content
