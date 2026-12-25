import gzip
import json
import runpy
from datetime import date
from pathlib import Path

SAVE_WEEK = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/scanner/scan-stats.py"))["save_week"]


def test_weekly_scan_stats_counts_only_allowed_events(tmp_path):
    log = tmp_path / "ktovladeet-access.log"

    def event(day, query, status=200):
        return f'192.0.2.1 - - [{day}:12:00:00 +0300] "GET /scan/hit.txt?o={query} HTTP/1.1" {status} 0\n'

    log.write_text(event("13/Dec/2026", "found&via=manual", 304)
                   + event("14/Dec/2026", "found&via=manual")
                   + event("12/Dec/2026", "deploy_check")
                   + event("12/Dec/2026", "error&via=manual", 401)
                   + event("12/Dec/2026", "open&cam=yes&barcode=12345"), encoding="utf-8")
    with gzip.open(log.with_suffix(".log.2.gz"), "wt", encoding="utf-8") as stream:
        stream.write(event("07/Dec/2026", "open&cam=yes") + event("06/Dec/2026", "open&cam=no"))
    output = tmp_path / "stats"
    output.mkdir()

    for today in (date(2026, 12, 14), date(2026, 12, 16)):
        target = SAVE_WEEK(log, output, today)
        assert target.name == "2026-12-07.json"
        assert json.loads(target.read_text(encoding="utf-8")) == {
            "from": "2026-12-07", "until": "2026-12-14", "total": 2,
            "counts": {"found&via=manual": 1, "open&cam=yes": 1},
        }
    assert list(output.iterdir()) == [target]


def test_standalone_without_current_log(tmp_path):
    import subprocess
    import sys

    log = tmp_path / "log[1]"
    old = tmp_path / "log[1].1"
    old.write_text('ip - - [07/Dec/2026:12:00:00 +0300] "GET /scan/hit.txt?o=open&cam=no HTTP/1.1" 200 0\n')
    (tmp_path / "log[1].2").hardlink_to(old)
    assert json.loads(SAVE_WEEK(log, tmp_path, date(2026, 12, 14)).read_text())["total"] == 1
    subprocess.run([sys.executable, "-I", "-B", "-S", SAVE_WEEK.__code__.co_filename, str(log), str(tmp_path)],
                   check=True, timeout=10)
