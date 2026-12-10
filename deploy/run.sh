#!/usr/bin/env bash
set -euo pipefail
release="$(realpath -- "$(dirname -- "$0")/..")"
exec "$release/.venv/bin/python" -m brands "$@"
