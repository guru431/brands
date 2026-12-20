"""Сохраняет сводку по событиям сканера из журнала Apache."""

import gzip
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from brands import clock

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
EVENT = re.compile(
    r'^\S+ \S+ \S+ \[(\d{2}/[A-Za-z]{3}/\d{4}):[^\]]+\] "GET /scan/hit\.txt\?o='
    r'(open&cam=(?:yes|no)|(?:found|unknown_brand|no_brand|unknown_code|error)&via=(?:manual|camera))'
    r' HTTP/[\d.]+" (?:200|304) '
)


def save_week(log: Path, output: Path, today: date) -> Path:
    end = today - timedelta(days=today.weekday())
    start = end - timedelta(days=7)
    week = [start + timedelta(days=offset) for offset in range(7)]
    days = {f"{day.day:02}/{MONTHS[day.month - 1]}/{day.year}" for day in week}
    rotations = [path for path in log.parent.glob(f"{log.name}.*")
                 if re.fullmatch(r"[1-9]\d*(?:\.gz)?", path.name.removeprefix(f"{log.name}."))]
    counts: Counter[str] = Counter()
    for path in [log, *rotations]:
        read = gzip.open if path.suffix == ".gz" else open
        with read(path, "rt", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                event = EVENT.match(line)
                if event and event[1] in days:
                    counts[event[2]] += 1

    target = output / f"{start.isoformat()}.json"
    summary = {"from": start.isoformat(), "until": end.isoformat(),
               "total": counts.total(), "counts": dict(sorted(counts.items()))}
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(summary, indent=2) + "\n")
            stream.close()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    today = clock.now().astimezone().date()
    print(save_week(Path(sys.argv[1]), Path(sys.argv[2]), today))
