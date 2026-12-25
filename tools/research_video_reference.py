"""Сохранить обезличенные реквизиты видео для исследования."""
import argparse
import re
from pathlib import Path


def _research_reference_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("metadata", type=Path, help="временный meta.json загрузчика")
    parser.add_argument("--out", type=Path, required=True, help="куда записать обезличенный meta.json")


def main() -> int:
    import datetime as dt
    import json

    from brands.fsutil import write_atomic

    parser = argparse.ArgumentParser(description=__doc__)
    _research_reference_args(parser)
    args = parser.parse_args()
    metadata = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
    video_id = metadata.get("video_id")
    if not isinstance(video_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id):
        raise ValueError("ожидается идентификатор видео YouTube")
    date = dt.date.fromisoformat(metadata["upload_date"]).strftime("%Y%m%d")
    duration = metadata.get("duration_sec")
    safe = {"url": f"https://youtu.be/{video_id}", "video_id": video_id, "upload_date": date}
    if type(duration) is int and duration > 0:
        safe["duration_sec"] = duration
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(args.out, (json.dumps(safe, indent=2) + "\n").encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
