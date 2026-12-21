#!/usr/bin/env bash
# Выкладка brands на debian: проверенный выпуск и его venv устанавливаются переключением current.
set -euo pipefail
HOST="${BRANDS_DEPLOY_HOST:?Set BRANDS_DEPLOY_HOST}"
PORT="${BRANDS_DEPLOY_PORT:-22}"
KEY="${BRANDS_DEPLOY_KEY:?Set BRANDS_DEPLOY_KEY}"
DEST=/opt/brands
SSH=(ssh -i "$KEY" -p "$PORT" "$HOST")

cd "$(dirname "$0")/.."
.venv/Scripts/python -m pytest -q
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "в дереве незакоммиченные изменения — выкладывается только HEAD" >&2
  exit 1
fi
REV="$(git rev-parse --short HEAD)"
RELEASE="$("${SSH[@]}" "mkdir -p $DEST/.releases $DEST/data && mktemp -d $DEST/.releases/$REV.XXXXXXXX")"
git archive HEAD src config deploy pyproject.toml | "${SSH[@]}" "tar -x -C '$RELEASE'"
"${SSH[@]}" "bash -s -- '$DEST' '$RELEASE'" <<'EOF'
set -euo pipefail
dest=$1
release=$2
cd "$release"
# mktemp закрывает каталог. Выпуск остаётся доступен только пользователю конвейера и root.
ln -s "$dest/data" data
python3 -m venv .venv
.venv/bin/python -m pip install -q -e .
exec 9>"$dest/.deploy.lock"
flock -x 9
previous="$(readlink -- "$dest/current" || true)"
history="$dest/data/deploy-history.tsv"
record() {
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "${release##*/}" "$previous" "$1" "$2" >> "$history"
}
if ! BRANDS_NO_DOTENV=1 .venv/bin/python -m brands check-config --strict; then
  record check_failed ""
  exit 1
fi
next="$dest/.current.${release##*/}"
trap 'rm -f -- "$next"' EXIT
ln -s "$release" "$next"
mv -Tf -- "$next" "$dest/current"
printf 'выложено: %s\n' "${release##*/}"
DIFF=0
changed=()
unit_state=()
for f in deploy/*.service deploy/*.timer; do
  unit="$(basename "$f")"
  state="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
  unit_state+=("$unit=${state:-absent}")
  if ! cmp -s "$f" "/etc/systemd/system/$unit"; then
    echo "юнит $unit отличается: sudo install -m 0644 $dest/current/$f /etc/systemd/system/ && sudo systemctl daemon-reload" >&2
    DIFF=2
    changed+=("$unit")
  fi
done
record active "changed=${changed[*]} enabled=${unit_state[*]}"
if [ -n "$previous" ]; then
  printf 'предыдущий выпуск: %s\nистория: %s\n' "$previous" "$history"
  printf 'для возврата под блокировкой %s/.deploy.lock замените current ссылкой на %s и сверяйте юниты с его deploy/\n' \
    "$dest" "$previous"
fi
exit "$DIFF"
EOF
