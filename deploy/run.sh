#!/usr/bin/env bash
set -euo pipefail
release="$(realpath -- "$(dirname -- "$0")/..")"
exec 8<"$release"
flock -s 8
case "$1" in
  nightly|weekly|monthly|backup-verified|close-stale-runs)
    exec 9>"$release/data/.cycle.lock"
    flock -x 9
    ;;
esac
exec "$release/.venv/bin/python" -m brands "$@"
