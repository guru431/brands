"""Скрипты сайта на JS (tests/js/*.test.js): чистые функции и поведение на минимальном DOM — через `node:test`;
без Node — пропуск."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
FILES = sorted((ROOT / "tests" / "js").glob("*.test.js"))


@pytest.mark.skipif(NODE is None, reason="нет Node.js")
@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_js(path):
    # У каждого файла свой процесс. Вложенный процесс `node --test` может удерживать каналы вывода после тайм-аута.
    result = subprocess.run([NODE, str(path)],
                            capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
