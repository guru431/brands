#!/usr/bin/env bash
# Выкладка brands на debian: проверенный выпуск и его venv устанавливаются переключением current.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/local-profile.sh ]; then
  # shellcheck source=/dev/null
  source deploy/local-profile.sh
fi
HOST="${BRANDS_DEPLOY_HOST:?Set BRANDS_DEPLOY_HOST}"
PORT="${BRANDS_DEPLOY_PORT:-22}"
KEY="${BRANDS_DEPLOY_KEY:?Set BRANDS_DEPLOY_KEY}"
DEST="${BRANDS_DEPLOY_DIR:-/opt/brands}"
ACCOUNT="${BRANDS_DEPLOY_ACCOUNT:-brands}"
CONFIG="${BRANDS_DEPLOY_CONFIG:-}"
absolute_path='^(/[a-zA-Z0-9_.-]+)+$'
for path in "$DEST" "${CONFIG:-/unused}"; do
  if [[ ! $path =~ $absolute_path || $path/ == *'/../'* || $path/ == *'/./'* ]]; then
    echo 'BRANDS_DEPLOY_DIR и BRANDS_DEPLOY_CONFIG требуют простых абсолютных путей' >&2
    exit 1
  fi
done
if [[ ! $ACCOUNT =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo 'Некорректное имя BRANDS_DEPLOY_ACCOUNT' >&2
  exit 1
fi
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=30 -i "$KEY" -p "$PORT" -- "$HOST")

REVISION="$(git rev-parse --verify HEAD)"
if [[ -x .venv/bin/python ]]; then
  PYTHON=.venv/bin/python
elif [[ -x .venv/Scripts/python ]]; then
  PYTHON=.venv/Scripts/python
else
  echo 'В .venv не найден интерпретатор Python' >&2
  exit 1
fi
"$PYTHON" -m pytest -q -m "not live and not manual" --timeout=300
if [ "$(git rev-parse --verify HEAD)" != "$REVISION" ] || [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "рабочая копия изменилась — выкладывается только проверенный коммит" >&2
  exit 1
fi
REV="$(git rev-parse --short "$REVISION")"
RELEASE="$("${SSH[@]}" "mkdir -p $DEST/.releases $DEST/data && mktemp -d $DEST/.releases/$REV.XXXXXXXX")"
suffix="${RELEASE#"$DEST/.releases/$REV."}"
if [[ $suffix == "$RELEASE" || ! $suffix =~ ^[a-zA-Z0-9]{8}$ ]]; then
  echo 'Сервер вернул неожиданный путь выпуска' >&2
  exit 1
fi
if ! git archive "$REVISION" src config deploy tools/check_transfers.py pyproject.toml constraints.txt |
    "${SSH[@]}" "cat > '$RELEASE/input.tar'"; then
  "${SSH[@]}" "rm -f -- '$RELEASE/input.tar' && rmdir -- '$RELEASE'"
  exit 1
fi
"${SSH[@]}" "bash -s -- '$DEST' '$RELEASE' '$ACCOUNT' '$CONFIG'" <<'EOF'
set -euo pipefail
dest=$1
release=$2
account=$3
config=$4
exec 9>"$dest/.deploy.lock"
flock -x 9
previous="$(readlink -- "$dest/current" || true)"
history="$dest/data/deploy-history.tsv"
schema=unknown
next="$dest/.current.${release##*/}"
record() {
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "${release##*/}" "$previous" "$1" "$2 $schema" >> "$history"
}
cleanup() {
  rm -f -- "$next"
  if [ "$(readlink -f -- "$dest/current" || true)" != "$release" ]; then
    record check_failed ""
    rm -rf -- "$release"
  fi
}
trap cleanup EXIT
cd "$release"
tar -xf input.tar
rm -- input.tar
ln -s "$dest/data" data
python3 -m venv .venv
.venv/bin/python -m pip install -q -c constraints.txt -e .
if [ -n "$config" ]; then
  export BRANDS_CONFIG="$config"
fi
check="$(BRANDS_NO_DOTENV=1 .venv/bin/python -m brands check-config --strict --offline)" || {
  printf '%s\n' "$check" >&2
  exit 1
}
printf '%s\n' "$check"
schema="$(printf '%s\n' "$check" | sed -n '/^schema_actual=/p')"
mkdir .systemd
for f in deploy/*.service deploy/*.timer; do
  sed -e "s|^User=brands\$|User=$account|" -e "s|^Group=brands\$|Group=$account|" \
      -e "s|^WorkingDirectory=/opt/brands\$|WorkingDirectory=$dest|" \
      -e "s|^ExecStart=/bin/bash /opt/brands/current/|ExecStart=/bin/bash $dest/current/|" \
      -e "s|^ReadWritePaths=/opt/brands/|ReadWritePaths=$dest/|" \
      "$f" > ".systemd/${f##*/}"
done
ln -s "$release" "$next"
mv -Tf -- "$next" "$dest/current"
printf 'выложено: %s\n' "${release##*/}"
DIFF=0
changed=()
unit_state=()
for f in .systemd/*.service .systemd/*.timer; do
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
  printf 'для возврата под блокировкой %s/.deploy.lock замените current ссылкой на %s и сверяйте юниты с прежним выпуском\n' \
    "$dest" "$previous"
fi
trap - EXIT
python3 deploy/prune-releases.py "$dest" "$previous"
exit "$DIFF"
EOF
